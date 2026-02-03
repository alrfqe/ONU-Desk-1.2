import os
import time
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, scoped_session
from models import Base, OLT, ONU

# Database Configuration
# Default to SQLite for local development if DB_URL not set
# Production (VM): postgresql://user:pass@localhost/oltdb
DB_URL = os.getenv('DATABASE_URL', 'sqlite:///olt_data.db')

engine = create_engine(DB_URL, echo=False)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

# Scoped session for thread safety
db_session = scoped_session(SessionLocal)

def init_db():
    """Initialize database tables"""
    print(f"Creating database tables at {DB_URL}...")
    Base.metadata.create_all(bind=engine)
    print("Database initialized.")

def get_db():
    """Dependency for generating DB sesions"""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

def seed_olts_from_env():
    """Seed OLTs from .env file into Database if empty"""
    db = SessionLocal()
    try:
        # Check if we have OLTs
        existing = db.query(OLT).count()
        if existing > 0:
            print("OLTs already exist in DB. Skipping seed.")
            return

        print("Seeding OLTs from environment variables...")
        from olt_client import OLTClient
        client = OLTClient()
        
        count = 0
        for olt_conf in client.olts:
            new_olt = OLT(
                name=olt_conf['name'],
                ip_address=olt_conf['ip'],
                community_ro=olt_conf['community'],
                community_rw='private', # Placeholder
                status='online'
            )
            db.add(new_olt)
            count += 1
        
        db.commit()
        print(f"Seeded {count} OLTs to database.")
            
    except Exception as e:
        print(f"Error seeding OLTs: {e}")
        db.rollback()
    finally:
        db.close()


# ============================================
# Fast Search Functions (Instant DB Queries)
# ============================================

def search_onu_by_sn(serial_number: str):
    """
    Search ONU by serial number - instant database lookup.
    Queries db_olts first (fresh data), then falls back to onus table.
    Returns dict with ONU data or None if not found.
    """
    from sqlalchemy import text
    db = SessionLocal()
    try:
        sn_clean = serial_number.replace(":", "").replace("-", "").upper()
        
        # Try db_olts first (more recent data from go-sync-worker)
        result = db.execute(text("""
            SELECT name, serial_number, cid, olt, status, odp, updated_at, 
                   olt_rx_power, onu_rx_power, ip_management
            FROM db_olts 
            WHERE serial_number = :sn
            LIMIT 1
        """), {"sn": sn_clean}).fetchone()
        
        if result:
            # Parse OLT name and interface from 'olt' field (e.g., "C320-PML-02 gpon-olt_1/2/15:20")
            olt_field = result[3] or ""
            parts = olt_field.split(" ", 1)
            olt_name = parts[0] if parts else "-"
            interface = parts[1] if len(parts) > 1 else "-"
            
            # Parse customer name from 'name' field (e.g., "FS.060125808101.MUHIMAH")
            name_field = result[0] or ""
            customer_name = name_field
            if "." in name_field:
                name_parts = name_field.split(".")
                if len(name_parts) >= 3:
                    customer_name = name_parts[-1].replace("-", " ")  # Get last part (customer name)
            
            # Parse phase_state from status field (e.g., "2026-02-02 17:00:30 SyncMib")
            status_field = result[4] or ""
            phase_state = "Unknown"
            if "SyncMib" in status_field or "Working" in status_field:
                phase_state = "SyncMib"
            elif "LOS" in status_field.upper():
                phase_state = "LOS"
            elif "DyingGasp" in status_field:
                phase_state = "DyingGasp"
            
            return {
                "success": True,
                "from_database": True,
                "olt_name": olt_name,
                "olt_ip": "-",  # Not available in db_olts
                "interface": interface,
                "interface_raw": "-",
                "customer_name": customer_name,
                "onu_name": name_field,
                "odp": result[5] or "-",  # odp
                "phase_state": phase_state,
                "last_status": status_field,
                "serial_number": result[1],  # serial_number
                "cid": result[2] or "-",  # cid
                "olt_rx_power": result[7] or "-",
                "onu_rx_power": result[8] or "-",
                "ip_management": result[9] or "-",
                "cached_at": result[6].isoformat() if result[6] else None  # updated_at
            }
        
        # Fallback to onus table (older data)
        onu = db.query(ONU).filter(ONU.serial_number == sn_clean).first()
        
        if not onu:
            onu = db.query(ONU).filter(ONU.serial_number.contains(sn_clean)).first()
        
        if not onu:
            onu = db.query(ONU).filter(ONU.serial_number.contains(serial_number)).first()
        
        if onu:
            return {
                "success": True,
                "from_database": True,
                "olt_name": onu.olt.name if onu.olt else "-",
                "olt_ip": onu.olt.ip_address if onu.olt else "-",
                "interface": onu.interface_name,
                "interface_raw": onu.interface_id,
                "customer_name": onu.description or onu.name or "-",
                "onu_name": onu.name or "",
                "odp": onu.odp_code or "-",
                "phase_state": onu.phase_state or "Unknown",
                "last_status": onu.status_text or "-",
                "serial_number": onu.serial_number,
                "cached_at": onu.updated_at.isoformat() if onu.updated_at else None
            }
        return None
    finally:
        db.close()


def search_onu_by_name(search_term: str):
    """
    Search ONU by CID/PPPoE username - instant database lookup.
    Queries db_olts first (fresh data by CID), then falls back to onus table.
    Returns dict with ONU data or None if not found.
    """
    from sqlalchemy import text
    db = SessionLocal()
    try:
        search_clean = search_term.strip()
        
        # Try db_olts first by CID (more recent data from go-sync-worker)
        result = db.execute(text("""
            SELECT name, serial_number, cid, olt, status, odp, updated_at, 
                   olt_rx_power, onu_rx_power, ip_management
            FROM db_olts 
            WHERE cid = :cid OR name ILIKE :name_pattern
            LIMIT 1
        """), {"cid": search_clean, "name_pattern": f"%{search_clean}%"}).fetchone()
        
        if result:
            # Parse OLT name and interface from 'olt' field
            olt_field = result[3] or ""
            parts = olt_field.split(" ", 1)
            olt_name = parts[0] if parts else "-"
            interface = parts[1] if len(parts) > 1 else "-"
            
            # Parse customer name from 'name' field
            name_field = result[0] or ""
            customer_name = name_field
            if "." in name_field:
                name_parts = name_field.split(".")
                if len(name_parts) >= 3:
                    customer_name = name_parts[-1].replace("-", " ")
            
            # Parse phase_state from status field
            status_field = result[4] or ""
            phase_state = "Unknown"
            if "SyncMib" in status_field or "Working" in status_field:
                phase_state = "SyncMib"
            elif "LOS" in status_field.upper():
                phase_state = "LOS"
            elif "DyingGasp" in status_field:
                phase_state = "DyingGasp"
            
            return {
                "success": True,
                "from_database": True,
                "olt_name": olt_name,
                "olt_ip": "-",
                "interface": interface,
                "interface_raw": "-",
                "customer_name": customer_name,
                "onu_name": name_field,
                "odp": result[5] or "-",
                "phase_state": phase_state,
                "last_status": status_field,
                "serial_number": result[1],
                "cid": result[2] or "-",
                "olt_rx_power": result[7] or "-",
                "onu_rx_power": result[8] or "-",
                "ip_management": result[9] or "-",
                "cached_at": result[6].isoformat() if result[6] else None
            }
        
        # Fallback to onus table
        onu = db.query(ONU).filter(ONU.name.contains(search_clean)).first()
        
        if onu:
            return {
                "success": True,
                "from_database": True,
                "olt_name": onu.olt.name if onu.olt else "-",
                "olt_ip": onu.olt.ip_address if onu.olt else "-",
                "interface": onu.interface_name,
                "interface_raw": onu.interface_id,
                "customer_name": onu.description or onu.name or "-",
                "onu_name": onu.name or "",
                "odp": onu.odp_code or "-",
                "phase_state": onu.phase_state or "Unknown",
                "last_status": onu.status_text or "-",
                "serial_number": onu.serial_number,
                "cached_at": onu.updated_at.isoformat() if onu.updated_at else None
            }
        return None
    finally:
        db.close()


def search_onu_suggestions(search_term: str, limit: int = 10):
    """
    Search ONUs by name/description for suggestions dropdown.
    Uses db_olts table for fresh data.
    Returns list of matching ONUs (up to limit).
    """
    from sqlalchemy import text
    db = SessionLocal()
    try:
        search_clean = search_term.strip()
        
        # Search in db_olts (fresh data from go-sync-worker)
        results_raw = db.execute(text("""
            SELECT name, serial_number, cid, olt, odp
            FROM db_olts 
            WHERE name ILIKE :pattern 
               OR cid ILIKE :pattern 
               OR serial_number ILIKE :pattern
            LIMIT :limit
        """), {"pattern": f"%{search_clean}%", "limit": limit}).fetchall()
        
        results = []
        for row in results_raw:
            name_field = row[0] or ""
            customer_name = name_field
            if "." in name_field:
                name_parts = name_field.split(".")
                if len(name_parts) >= 3:
                    customer_name = name_parts[-1].replace("-", " ")
            
            olt_field = row[3] or ""
            parts = olt_field.split(" ", 1)
            olt_name = parts[0] if parts else "-"
            interface = parts[1] if len(parts) > 1 else "-"
            
            results.append({
                "serial_number": row[1] or "",
                "name": name_field,
                "customer_name": customer_name,
                "olt_name": olt_name,
                "odp": row[4] or "-",
                "interface": interface
            })
        
        return results
    finally:
        db.close()


def upsert_onu(olt_id: int, onu_data: dict):
    """
    Insert or update ONU in database.
    Returns True if successful.
    """
    db = SessionLocal()
    try:
        sn = onu_data.get('sn')
        if not sn:
            return False
        
        # Use merge pattern for thread-safe upsert
        # First try to find existing
        existing = db.query(ONU).filter(ONU.serial_number == sn).first()
        
        if existing:
            # Update existing
            existing.olt_id = olt_id  # Update OLT in case moved
            existing.interface_name = onu_data.get('interface_name', existing.interface_name)
            existing.interface_id = onu_data.get('interface_id', existing.interface_id)
            existing.name = onu_data.get('name', existing.name)
            existing.description = onu_data.get('description', existing.description)
            existing.phase_state = onu_data.get('phase_state', existing.phase_state)
            existing.status_text = onu_data.get('status_text', existing.status_text)
            existing.optical_rx_power = onu_data.get('rx_power', existing.optical_rx_power)
            existing.last_online = onu_data.get('last_online', existing.last_online)
            existing.last_down_cause = onu_data.get('last_down_cause', existing.last_down_cause)
            existing.odp_code = onu_data.get('odp_code', existing.odp_code)
            db.commit()
        else:
            # Try insert, handle race condition
            try:
                new_onu = ONU(
                    olt_id=olt_id,
                    serial_number=sn,
                    interface_name=onu_data.get('interface_name', ''),
                    interface_id=onu_data.get('interface_id', ''),
                    name=onu_data.get('name'),
                    description=onu_data.get('description'),
                    phase_state=onu_data.get('phase_state'),
                    status_text=onu_data.get('status_text'),
                    optical_rx_power=onu_data.get('rx_power'),
                    last_online=onu_data.get('last_online'),
                    last_down_cause=onu_data.get('last_down_cause'),
                    odp_code=onu_data.get('odp_code')
                )
                db.add(new_onu)
                db.commit()
            except Exception:
                # Race condition - another process inserted, just update instead
                db.rollback()
                existing = db.query(ONU).filter(ONU.serial_number == sn).first()
                if existing:
                    existing.olt_id = olt_id
                    existing.phase_state = onu_data.get('phase_state', existing.phase_state)
                    existing.status_text = onu_data.get('status_text', existing.status_text)
                    db.commit()
        
        return True
    except Exception as e:
        db.rollback()
        # Silently handle - these are non-critical sync errors
        return False
    finally:
        db.close()


def get_onu_count():
    """Get total ONU count in database."""
    db = SessionLocal()
    try:
        return db.query(ONU).count()
    finally:
        db.close()


def get_olt_db_id(olt_name: str):
    """Get OLT database ID by name."""
    db = SessionLocal()
    try:
        olt = db.query(OLT).filter(OLT.name == olt_name).first()
        return olt.id if olt else None
    finally:
        db.close()

