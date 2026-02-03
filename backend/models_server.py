import os
from sqlalchemy import create_engine, Column, Integer, String, DateTime, ForeignKey, Text, Index
from sqlalchemy.orm import sessionmaker, relationship, declarative_base
from sqlalchemy.sql import func

Base = declarative_base()

class OLT(Base):
    __tablename__ = 'olts'

    id = Column(Integer, primary_key=True)
    name = Column(String(100), unique=True, nullable=False)
    ip_address = Column(String(50), nullable=False)
    community_ro = Column(String(100), nullable=False)
    community_rw = Column(String(100), nullable=True)
    status = Column(String(20), default='online')  # online, offline
    last_sync_at = Column(DateTime(timezone=True))
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    
    onus = relationship("ONU", back_populates="olt", cascade="all, delete-orphan")

    def __repr__(self):
        return f"<OLT(name='{self.name}', ip='{self.ip_address}')>"


class ONU(Base):
    __tablename__ = 'onus'

    id = Column(Integer, primary_key=True)
    olt_id = Column(Integer, ForeignKey('olts.id'), nullable=False)
    
    # Identification
    interface_name = Column(String(100), nullable=False) # e.g. gpon-olt_1/2/9:110
    interface_id = Column(String(100), nullable=False)   # Internal index/OID suffix
    serial_number = Column(String(50), unique=True, nullable=False)
    
    # Customer Info
    name = Column(String(200)) # Customer Name (extracted)
    cid = Column(String(50), index=True) # CID/SID
    description = Column(Text)
    odp_code = Column(String(50))
    
    # Status
    phase_state = Column(String(50)) # Working, LOS, Offline
    status_text = Column(String(100)) # Online since... / Offline due to...
    last_status_at = Column(DateTime(timezone=True)) # Specific timestamp from logs
    
    # Technical Data
    optical_rx_power = Column(String(20))
    last_online = Column(String(50))
    last_down_cause = Column(String(50))
    
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    first_seen_at = Column(DateTime(timezone=True), server_default=func.now())

    # Relationships
    olt = relationship("OLT", back_populates="onus")

    # Indexes for fast searching
    __table_args__ = (
        Index('idx_onu_serial', 'serial_number'),
        Index('idx_onu_name', 'name'), # For CID search
        Index('idx_onu_odp', 'odp_code'),
    )

    def __repr__(self):
        return f"<ONU(sn='{self.serial_number}', name='{self.name}')>"

class SyncLog(Base):
    __tablename__ = 'sync_logs'
    
    id = Column(Integer, primary_key=True)
    olt_name = Column(String(100))
    status = Column(String(20)) # success, failed
    onus_count = Column(Integer, default=0)
    duration_ms = Column(Integer)
    error_message = Column(Text)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

class DbOlt(Base):
    __tablename__ = 'db_olts'

    id = Column(Integer, primary_key=True)
    name = Column(String(255))               # FIBERSTREAM.010225309101.ISTI-ASTUTI
    serial_number = Column(String(50), unique=True, index=True) # CDTC1DDDC028
    cid = Column(String(50), index=True)     # 010225309101
    olt = Column(String(100))                # OLT Name + Interface
    status = Column(String(255))             # "2026-01-27 03:56:59 ONU is currently online"
    odp = Column(String(100))                # ODP-1169
    
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

class SyncStatus(Base):
    __tablename__ = 'sync_status'
    
    worker_id = Column(String(50), primary_key=True) # e.g. "worker_brth"
    current_olt = Column(String(100))
    current_olt_index = Column(Integer, default=0)  # 1-23
    total_olts = Column(Integer, default=23)
    total_onus = Column(Integer, default=0)
    processed_onus = Column(Integer, default=0)
    status = Column(String(50)) # Running, Sleeping, Error
    cycle_started_at = Column(DateTime(timezone=True))  # When cycle started
    next_sync_at = Column(DateTime(timezone=True))       # When next cycle
    cycle_interval_seconds = Column(Integer, default=300) # 5 min default
    last_update = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

class OltSyncStats(Base):
    """Per-OLT sync statistics"""
    __tablename__ = 'olt_sync_stats'
    
    id = Column(Integer, primary_key=True)
    olt_name = Column(String(100), unique=True, index=True)
    olt_ip = Column(String(50))
    last_sync_at = Column(DateTime(timezone=True))
    last_sync_duration_ms = Column(Integer)
    last_onu_count = Column(Integer, default=0)
    status = Column(String(20), default='pending')  # success, failed, syncing, pending
    error_message = Column(Text)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
