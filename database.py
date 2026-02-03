import os
import time
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, scoped_session
from models import Base, OLT, ONU, DbOlt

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

def _parse_db_olt_result(db_olt):
    """Parse DbOlt record into standard result format"""
    # Parse olt field (e.g., "C320-SQUARE gpon-olt_1/1/10:115")
    olt_name = "-"
    interface = ""
    if db_olt.olt:
        parts = db_olt.olt.split(' ', 1)
        olt_name = parts[0]
        if len(parts) > 1:
            interface = parts[1]
    
    # Parse customer name from name field (e.g., "FIBERSTREAM.010523365501.ARIS-DIANTO")
    customer_name = "-"
    if db_olt.name:
        if '.' in db_olt.name:
            parts = db_olt.name.split('.')
            customer_name = parts[-1].replace('-', ' ')
        else:
            customer_name = db_olt.name
    
    # Parse phase_state from status field
    # Status format: "2026-02-03 02:24:17 Logging" or "0000-00-00 00:00:00 LOS"
    phase_state = "Unknown"
    if db_olt.status:
        status_lower = db_olt.status.lower()
        # Extract just the status word (last part after datetime)
        status_parts = db_olt.status.split()
        status_word = status_parts[-1] if status_parts else ""
        
        if 'syncmib' in status_lower or 'working' in status_lower:
            phase_state = status_word  # Keep original: SyncMib or Working
        elif 'online' in status_lower:
            phase_state = "Online"
        elif 'los' in status_lower:
            phase_state = "LOS"  # Keep as LOS, don't change to Unknown
        elif 'logging' in status_lower:
            phase_state = "Logging"  # Logging state - not online
        elif 'dyinggasp' in status_lower or 'dying' in status_lower or 'power' in status_lower:
            phase_state = "POWER FAIL"  # Show as POWER FAIL
        else:
            # Use the actual status word instead of Unknown
            phase_state = status_word if status_word else "Unknown"
    
    return {
        "success": True,
        "from_database": True,
        "olt_name": olt_name,
        "interface": interface,
        "customer_name": customer_name,
        "onu_name": db_olt.name or "",
        "odp": db_olt.odp or "-",
        "phase_state": phase_state,
        "last_status": db_olt.status or "-",
        "serial_number": db_olt.serial_number,
        "cid": db_olt.cid,
        "cached_at": db_olt.updated_at.isoformat() if db_olt.updated_at else None
    }

def search_onu_by_sn(serial_number: str):
    """
    Search ONU by serial number - instant database lookup.
    Returns dict with ONU data or None if not found.
    """
    db = SessionLocal()
    try:
        sn_clean = serial_number.replace(":", "").replace("-", "").upper()
        
        # First try db_olts table (primary source from sync worker)
        db_olt = db.query(DbOlt).filter(DbOlt.serial_number.ilike(f'%{sn_clean}%')).first()
        if db_olt:
            return _parse_db_olt_result(db_olt)
        
        # Fallback to onus table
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
    Search ONU by CID/PPPoE username in name field - instant database lookup.
    Returns dict with ONU data or None if not found.
    """
    db = SessionLocal()
    try:
        search_clean = search_term.strip()
        
        # First try db_olts table by CID (primary source from sync worker)
        db_olt = db.query(DbOlt).filter(
            (DbOlt.cid == search_clean) | 
            (DbOlt.name.ilike(f'%{search_clean}%'))
        ).first()
        if db_olt:
            return _parse_db_olt_result(db_olt)
        
        # Fallback to onus table - Search in name field (contains CID)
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
    Returns list of matching ONUs (up to limit).
    """
    db = SessionLocal()
    try:
        search_clean = search_term.strip()
        
        # Search in name, description fields (case-insensitive)
        onus = db.query(ONU).filter(
            (ONU.name.ilike(f'%{search_clean}%')) |
            (ONU.description.ilike(f'%{search_clean}%')) |
            (ONU.serial_number.ilike(f'%{search_clean}%'))
        ).limit(limit).all()
        
        results = []
        for onu in onus:
            results.append({
                "serial_number": onu.serial_number,
                "name": onu.name or "",
                "customer_name": onu.description or onu.name or "",
                "olt_name": onu.olt.name if onu.olt else "-",
                "odp": onu.odp_code or "-",
                "interface": onu.interface_name or ""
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
    """Get total ONU count in database (from db_olts table)."""
    db = SessionLocal()
    try:
        # Primary count from db_olts (sync worker data)
        count = db.query(DbOlt).count()
        if count > 0:
            return count
        # Fallback to onus table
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

