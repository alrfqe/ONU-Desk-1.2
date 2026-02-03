"""
OLT Client - Fast SNMP Reader (READ-ONLY)
Optimized for speed using GETBULK and parallel processing.
Inspired by Smart OLT's approach.

Strategy:
1. Use SNMP GETBULK for faster table retrieval
2. Parallel queries to all OLTs simultaneously  
3. Incremental cache updates (not full replace)
4. Only fetch details for matched device
"""

import os
import re
import json
import asyncio
import threading
import time
import random  # For randomizing OLT search order
from datetime import datetime
from dotenv import load_dotenv
from pysnmp.hlapi.v3arch.asyncio import (
    SnmpEngine, CommunityData, UdpTransportTarget, ContextData,
    ObjectType, ObjectIdentity, get_cmd, bulk_cmd
)

load_dotenv()

# ZTE OLT OIDs (READ-ONLY)
ZTE_ONU_SN = '1.3.6.1.4.1.3902.1012.3.28.1.1.5'
ZTE_ONU_NAME = '1.3.6.1.4.1.3902.1012.3.28.1.1.2'   # .2 is Name
ZTE_ONU_DESCR = '1.3.6.1.4.1.3902.1012.3.28.1.1.3'  # .3 is Description
ZTE_ONU_PHASE_STATE = '1.3.6.1.4.1.3902.1012.3.28.2.1.4'
ZTE_ONU_LAST_DOWN_CAUSE = '1.3.6.1.4.1.3902.1012.3.28.2.1.7'
ZTE_ONU_LAST_ONLINE = '1.3.6.1.4.1.3902.1012.3.28.2.1.6'

# Cache settings
CACHE_FILE = os.path.join(os.path.dirname(__file__), 'onu_cache.json')

# SNMP settings for speed - aggressively optimized for 23 OLTs
SNMP_TIMEOUT = 0.8  # Aggressive timeout for fast response
SNMP_RETRIES = 1
BULK_SIZE = 200  # Large bulk size to minimize round trips

PHASE_STATE_MAP = {
    1: "Logging", 2: "LOS", 3: "SyncMib", 4: "Working",
    5: "DyingGasp", 6: "AuthFail", 7: "Offline"
}

LAST_DOWN_CAUSE_MAP = {
    0: "Unknown", 1: "Power Fail", 2: "Wire Down", 3: "ONU Deregister",
    4: "OLT Admin Down", 5: "Unknown", 6: "LOS", 7: "LOF",
    8: "LCDG", 9: "Currently Online"
}


def headers_check(text):
    if not text: return False
    return "FIBERSTREAM" in text or "ODP" in text

def decode_zte_index(index_str):
    """Decode ZTE ONU index to readable port format."""
    try:
        parts = index_str.split('.')
        if len(parts) >= 2:
            base = int(parts[0])
            onu_id = int(parts[1]) if len(parts) > 1 else 0
            slot = (base >> 16) & 0xFF
            port = (base >> 8) & 0xFF
            return f"gpon-olt_1/{slot}/{port}:{onu_id}"
        return index_str
    except:
        return index_str


def extract_odp(name_str):
    """Extract ODP code from ONU name/description."""
    if not name_str:
        return "-"
    match = re.search(r'ODP[-_]?(\d+[-\w]*)', name_str, re.IGNORECASE)
    if match:
        return f"ODP-{match.group(1)}"
    if len(name_str) < 30:
        return name_str
    return "-"


def decode_sn(raw_val):
    """Decode serial number from SNMP value."""
    try:
        if hasattr(raw_val, 'asOctets'):
            octets = raw_val.asOctets()
            hex_val = octets.hex().upper()
            vendor = octets[:4].decode('ascii', errors='ignore')
            sn_hex = hex_val[8:].upper()
            return f"{vendor}{sn_hex}"
    except:
        pass
    return str(raw_val).upper()


class OLTClient:
    def __init__(self):
        self.olts = self._parse_olt_list()
        self.enabled = len(self.olts) > 0
        self._cache = {}
        self._cache_lock = threading.Lock()
        self._olt_hit_count = {}  # Track which OLTs are most productive
        self._load_cache()
        
        if self.enabled:
            print(f"  📡 OLT Client initialized: {len(self.olts)} OLT(s)")
    
    def _parse_olt_list(self):
        """Parse OLT_LIST from env."""
        olt_list = os.getenv('OLT_LIST', '')
        result = []
        
        if not olt_list:
            ip = os.getenv('OLT_IP')
            community = os.getenv('OLT_COMMUNITY', 'public')
            if ip:
                result.append({'name': ip, 'ip': ip, 'community': community})
            return result
        
        for entry in olt_list.split(';'):
            parts = entry.strip().split(':')
            if len(parts) >= 3:
                result.append({
                    'name': parts[0], 'ip': parts[1], 'community': parts[2]
                })
            elif len(parts) == 2:
                result.append({
                    'name': parts[0], 'ip': parts[0], 'community': parts[1]
                })
        return result
    
    def _load_cache(self):
        """Load cache from JSON file."""
        try:
                with open(CACHE_FILE, 'r') as f:
                    data = json.load(f)
                    self._cache = data.get('cache', {})
                    self._olt_hit_count = data.get('olt_hit_count', {})
                    print(f"  📦 Cache loaded: {len(self._cache)} ONUs")
        except Exception as e:
            print(f"  ⚠️ Cache load error: {e}")
            self._cache = {}
    
    def _save_cache(self):
        """Save cache to JSON file."""
        try:
            with open(CACHE_FILE, 'w') as f:
                json.dump({
                    'cache': self._cache,
                    'olt_hit_count': self._olt_hit_count,
                    'last_update': datetime.now().isoformat()
                }, f, indent=2)
        except Exception as e:
            print(f"  ⚠️ Cache save error: {e}")

    async def _snmp_get(self, olt, oid, index):
        """Perform single SNMP GET."""
        try:
            transport = await UdpTransportTarget.create(
                (olt['ip'], 161), timeout=SNMP_TIMEOUT, retries=SNMP_RETRIES
            )
            errorIndication, errorStatus, _, varBinds = await get_cmd(
                SnmpEngine(),
                CommunityData(olt['community'], mpModel=1),
                transport,
                ContextData(),
                ObjectType(ObjectIdentity(f"{oid}.{index}"))
            )
            if not errorIndication and not errorStatus and varBinds:
                return varBinds[0][1]
        except:
            pass
        return None

    async def _bulk_search_sn(self, olt, search_sn):
        """
        Fast search using GETBULK - fetch SNs in bulk until found.
        Much faster than walking one-by-one.
        """
        search_clean = search_sn.replace(":", "").replace("-", "").upper()
        
        try:
            transport = await UdpTransportTarget.create(
                (olt['ip'], 161), timeout=SNMP_TIMEOUT, retries=SNMP_RETRIES
            )
            
            current_oid = ObjectIdentity(ZTE_ONU_SN)
            
            while True:
                errorIndication, errorStatus, _, varBinds = await bulk_cmd(
                    SnmpEngine(),
                    CommunityData(olt['community'], mpModel=1),
                    transport,
                    ContextData(),
                    0, BULK_SIZE,  # non-repeaters=0, max-repetitions=BULK_SIZE
                    ObjectType(current_oid)
                )
                
                if errorIndication or errorStatus or not varBinds:
                    break
                
                for varBind in varBinds:
                    oid_str = str(varBind[0])
                    
                    # Check if still in SN table
                    if not oid_str.startswith(ZTE_ONU_SN):
                        return None
                    
                    decoded = decode_sn(varBind[1])
                    if search_clean in decoded or decoded in search_clean:
                        idx = oid_str.replace(ZTE_ONU_SN + ".", "")
                        return idx
                    
                    # Update for next iteration
                    current_oid = varBind[0]
                
                # If we got less than BULK_SIZE, we've reached the end
                if len(varBinds) < BULK_SIZE:
                    break
                    
        except Exception as e:
            print(f"    Bulk search error ({olt['name']}): {e}")
        
        return None

    async def _bulk_search_by_name(self, olt, search_cid):
        """
        Search ONU by matching CID/PPPoE in ONU name.
        ONU names are typically formatted as: FIBERSTREAM.010821992501.CUSTOMER-NAME
        """
        search_clean = search_cid.strip()
        
        try:
            transport = await UdpTransportTarget.create(
                (olt['ip'], 161), timeout=SNMP_TIMEOUT, retries=SNMP_RETRIES
            )
            
            current_oid = ObjectIdentity(ZTE_ONU_NAME)
            
            while True:
                errorIndication, errorStatus, _, varBinds = await bulk_cmd(
                    SnmpEngine(),
                    CommunityData(olt['community'], mpModel=1),
                    transport,
                    ContextData(),
                    0, BULK_SIZE,
                    ObjectType(current_oid)
                )
                
                if errorIndication or errorStatus or not varBinds:
                    break
                
                for varBind in varBinds:
                    oid_str = str(varBind[0])
                    
                    # Check if still in ONU Name table
                    if not oid_str.startswith(ZTE_ONU_NAME):
                        return None
                    
                    name_val = str(varBind[1]) if varBind[1] else ""
                    
                    # Match CID in name (e.g., "FIBERSTREAM.010821992501.NAMA")
                    if search_clean in name_val:
                        idx = oid_str.replace(ZTE_ONU_NAME + ".", "")
                        return idx
                    
                    current_oid = varBind[0]
                
                if len(varBinds) < BULK_SIZE:
                    break
                    
        except Exception as e:
            print(f"    Bulk name search error ({olt['name']}): {e}")
        
        return None

    async def _search_olt_by_name(self, olt, search_cid):
        """Search single OLT for device by CID/name."""
        try:
            index = await self._bulk_search_by_name(olt, search_cid)
            if index:
                return await self._get_onu_details(olt, index)
        except Exception as e:
            print(f"    Name search error ({olt['name']}): {e}")
        return None

    async def _search_all_olts_by_name(self, search_cid):
        """Search ALL OLTs by CID/name in parallel."""
        # Randomize OLT order for better average search time
        olts_shuffled = self.olts.copy()
        random.shuffle(olts_shuffled)
        
        tasks = [
            asyncio.create_task(self._search_olt_by_name(olt, search_cid))
            for olt in olts_shuffled
        ]
        
        # Timeout set to 120s for 23 OLTs (avg ~5s per OLT)
        for coro in asyncio.as_completed(tasks, timeout=120):
            try:
                result = await coro
                if result and result.get("success"):
                    for t in tasks:
                        if not t.done():
                            t.cancel()
                    return result
            except asyncio.TimeoutError:
                break
            except:
                pass
        
        return {"success": False, "message": "Device not found on any OLT"}

    async def _get_onu_details(self, olt, index):
        """Fetch ONU details by index - parallel fetches."""
        try:
            # Parallel fetch all details
            descr, name, phase, cause, online = await asyncio.gather(
                self._snmp_get(olt, ZTE_ONU_DESCR, index),
                self._snmp_get(olt, ZTE_ONU_NAME, index),
                self._snmp_get(olt, ZTE_ONU_PHASE_STATE, index),
                self._snmp_get(olt, ZTE_ONU_LAST_DOWN_CAUSE, index),
                self._snmp_get(olt, ZTE_ONU_LAST_ONLINE, index)
            )
            
            # Process phase state
            phase_state = "Unknown"
            if phase:
                try:
                    phase_state = PHASE_STATE_MAP.get(int(phase), f"Code {phase}")
                except:
                    phase_state = str(phase)
            
            # Process last down cause
            last_cause = "Unknown"
            if cause:
                try:
                    last_cause = LAST_DOWN_CAUSE_MAP.get(int(cause), f"Code {cause}")
                except:
                    last_cause = str(cause)
            
            # Last online time
            last_online = str(online) if online else "-"
            
            # Build status message
            if phase_state == "Working":
                last_status = f"Online since {last_online}"
            else:
                last_status = f"{last_cause} (Last: {last_online})"
            
            customer_name = str(descr) if descr else "-"
            onu_name = str(name) if name else ""
            odp = extract_odp(onu_name)
            
            return {
                "success": True,
                "olt_name": olt['name'],
                "olt_ip": olt['ip'],
                "interface": decode_zte_index(index),
                "interface_raw": index,
                "customer_name": customer_name,
                "onu_name": onu_name,
                "odp": odp,
                "phase_state": phase_state,
                "last_status": last_status,
                "cached_at": datetime.now().isoformat()
            }
        except Exception as e:
            print(f"    Detail fetch error: {e}")
            return None

    async def _search_olt(self, olt, serial_number):
        """Search single OLT for device."""
        try:
            # Fast bulk search
            index = await self._bulk_search_sn(olt, serial_number)
            if index:
                return await self._get_onu_details(olt, index)
        except Exception as e:
            print(f"    Search error ({olt['name']}): {e}")
        return None

    async def _search_all_olts_parallel(self, serial_number, progress_callback=None):
        """Search ALL OLTs in parallel - return first success with optional progress tracking."""
        # Smart prioritization: Sort by hit count first, then randomize
        olts_sorted = sorted(
            self.olts, 
            key=lambda o: self._olt_hit_count.get(o['name'], 0),
            reverse=True
        )
        # Add some randomness to avoid always same order
        # Top 30% stay in order, rest is randomized
        top_count = max(1, len(olts_sorted) // 3)
        top_olts = olts_sorted[:top_count]
        rest_olts = olts_sorted[top_count:]
        random.shuffle(rest_olts)
        olts_final = top_olts + rest_olts
        
        tasks = [
            asyncio.create_task(self._search_olt(olt, serial_number))
            for olt in olts_final
        ]
        
        checked = 0
        total = len(tasks)
        
        # Use as_completed for race-style return
        # Timeout set to 120s for 23 OLTs (avg ~5s per OLT)
        for coro in asyncio.as_completed(tasks, timeout=120):
            try:
                result = await coro
                checked += 1
                
                # Call progress callback
                if progress_callback and checked <= total:
                    # Find which OLT finished
                    for i, task in enumerate(tasks):
                        if task.done() and task == coro:
                            olt_name = olts_final[i]['name'] if i < len(olts_final) else '?'
                            progress_callback({
                                'checked': checked,
                                'total': total,
                                'current_olt': olt_name,
                                'found': result is not None and result.get('success', False)
                            })
                            break
                
                if result and result.get("success"):
                    # Cancel remaining tasks
                    for t in tasks:
                        if not t.done():
                            t.cancel()
                    return result
            except asyncio.TimeoutError:
                break
            except:
                checked += 1
                if progress_callback:
                    progress_callback({'checked': checked, 'total': total, 'current_olt': '?', 'found': False})
        
        return {"success": False, "message": "Device not found on any OLT"}

    async def _bulk_walk_all_onus(self, olt):
        """
        Perform a full dump of ALL ONUs in the OLT for database sync.
        Fetches: SN, Name, PhaseState, RxPower, LastDown, LastOnline
        Optimized to use fewer requesting loops.
        """
        results = {}
        
        try:
            transport = await UdpTransportTarget.create(
                (olt['ip'], 161), timeout=2.0, retries=2
            )
            
            # Helper to walk a table
            async def walk_oid(root_oid):
                data = {}
                current_oid = ObjectIdentity(root_oid)
                while True:
                    error, status, _, binds = await bulk_cmd(
                        SnmpEngine(),
                        CommunityData(olt['community'], mpModel=1),
                        transport,
                        ContextData(), 0, 100, # Large bulk
                        ObjectType(current_oid)
                    )
                    if error or status or not binds: break
                    
                    for var in binds:
                        oid_str = str(var[0])
                        if not oid_str.startswith(root_oid): return data
                        
                        # Extract index (interface ID)
                        # OID format: root_oid.index
                        idx = oid_str.replace(root_oid + ".", "")
                        data[idx] = var[1]
                        current_oid = var[0]
                    
                    if len(binds) < 100: break
                return data

            # Parallel Fetch of all tables
            # This is hella fast compared to serial
            print(f"[{olt['name']}] Dumping OLT tables...")
            
            # We need these 6 tables
            # We need these tables
            t_sn, t_name, t_descr, t_phase, t_cause, t_online, t_rx = await asyncio.gather(
                walk_oid(ZTE_ONU_SN),
                walk_oid(ZTE_ONU_NAME),
                walk_oid(ZTE_ONU_DESCR),
                walk_oid(ZTE_ONU_PHASE_STATE),
                walk_oid(ZTE_ONU_LAST_DOWN_CAUSE),
                walk_oid(ZTE_ONU_LAST_ONLINE),
                # Rx Power OID
                walk_oid('1.3.6.1.4.1.3902.1012.3.50.12.1.1.10') 
            )
            
            print(f"[{olt['name']}] Processing {len(t_sn)} ONUs...")
            
            # Combine data based on Index
            processed_list = []
            
            for index, sn_val in t_sn.items():
                sn = decode_sn(sn_val)
                
                # Basic fields extraction
                name_raw = str(t_name.get(index, ''))
                descr_raw = str(t_descr.get(index, ''))
                phase = int(t_phase.get(index, 0)) if index in t_phase else 0
                cause = int(t_cause.get(index, 0)) if index in t_cause else 0
                online = str(t_online.get(index, ''))
                rx_raw = int(t_rx.get(index, 0)) if index in t_rx else 0
                rx_power = f"{(rx_raw - 65536)/100:.2f}" if rx_raw > 30000 else str(rx_raw)

                # Improved Parsing Logic
                # Check BOTH Name and Description for the "FIBERSTREAM" pattern or similar
                
                full_name = name_raw
                cid = ""
                customer_name = name_raw
                
                def parse_info(text):
                    import re
                    # Pattern: FIBERSTREAM.<digits>.<name>
                    match = re.search(r'FIBERSTREAM\.(\d+)\.(.+)', text)
                    if match:
                        return match.group(1), match.group(2).strip()
                    return None, None

                def fallback_parse(text):
                    parts = text.split('.')
                    if len(parts) >= 3 and 'FIBERSTREAM' in parts[0]:
                        return parts[1], ".".join(parts[2:])
                    return None, None
                
                # Try parsing both fields
                cid_descr, cust_descr = parse_info(descr_raw)
                cid_name, cust_name = parse_info(name_raw)
                
                # Decision logic: Priority to the one with valid CID
                if cid_descr:
                    cid = cid_descr
                    customer_name = cust_descr
                    full_name = descr_raw
                elif cid_name:
                    cid = cid_name
                    customer_name = cust_name
                    full_name = name_raw
                else:
                    # Fallback logic
                    cid_descr, cust_descr = fallback_parse(descr_raw)
                    cid_name, cust_name = fallback_parse(name_raw)
                    
                    if cid_descr:
                        cid = cid_descr
                        customer_name = cust_descr
                        full_name = descr_raw
                    elif cid_name:
                        cid = cid_name
                        customer_name = cust_name
                        full_name = name_raw
                    else:
                        # No CID found. Use whichever looks "richer" or longer
                        # User issue: Name="FIBERSTREAM..." but Descr="ODP-538".
                        # Previous logic favored Descr if "headers_check" (FIBERSTREAM or ODP) was true.
                        # But "ODP-538" passes headers_check("ODP").
                        
                        # New Logic: If one has "FIBERSTREAM" and other doesn't, use that.
                        if "FIBERSTREAM" in name_raw and "FIBERSTREAM" not in descr_raw:
                            full_name = name_raw
                            customer_name = name_raw
                        elif "FIBERSTREAM" in descr_raw and "FIBERSTREAM" not in name_raw:
                            full_name = descr_raw
                            customer_name = descr_raw
                        else:
                            # Both generic or both rich. Use longer one usually better?
                            # Or default to Name as per user report "padahal dari detail info sudah lengkap"
                            if len(descr_raw) > len(name_raw):
                                full_name = descr_raw
                                customer_name = descr_raw
                            else:
                                full_name = name_raw
                                customer_name = name_raw

                # 2. ODP Parsing (Check both fields)
                odp = extract_odp(name_raw)
                if odp == "-":
                    odp = extract_odp(descr_raw)
                
                # 3. Status Text Mapping (Custom per user request)
                # 1:Logging, 2:LOS, 3:SyncMib, 4:Working, 5:DyingGasp, 6:AuthFail, 7:Offline
                PHASE_MAP_CUSTOM = {
                    0: "Unknown",
                    1: "Logging", 
                    2: "LOS", 
                    3: "SyncMib", 
                    4: "ONU is currently online", 
                    5: "Power fail", 
                    6: "AuthFail", 
                    7: "Offline"
                }
                
                phase_text = PHASE_MAP_CUSTOM.get(phase, f"Code {phase}")
                
                # 4. Last Status Parsing
                # We need to extract the timestamp from the LAST status log provided by SNMP
                # The SNMP `last_online` (ZTE_ONU_LAST_ONLINE) usually returns a string like "2026-01-25 12:23:02"
                
                last_time_str = str(online).strip() if online else "-"
                
                # Cause mapping
                cause_text = LAST_DOWN_CAUSE_MAP.get(cause, f"Code {cause}")
                if cause_text == "Currently Online": 
                    cause_text = "ONU is currently online"
                
                # Construct combined status
                final_status_text = phase_text
                
                # Logic from user request:
                # "Status: 10   2026-01-25 12:23:02    ONU is currently online" (Example log)
                # We need to determine the REAL current status based on phase state
                
                if phase == 4: # Working
                    final_status_text = "ONU is currently online"
                elif phase == 2: # LOS
                    final_status_text = "LOS"
                elif phase == 5: # DyingGasp
                    final_status_text = "Power fail"
                elif phase == 7: # Offline
                    final_status_text = cause_text
                
                # 5. Last Status Timestamp
                # Extract timestamp from last_time_str if it matches YYYY-MM-DD HH:MM:SS
                last_status_at = None
                try:
                    # Simple check for YYYY-MM-DD format
                    if len(last_time_str) >= 19 and last_time_str[0:4].isdigit():
                         # Parse naive string to datetime object
                         dt_str = last_time_str[:19] # Truncate checks
                         last_status_at = datetime.strptime(dt_str, "%Y-%m-%d %H:%M:%S")
                except:
                    pass

                # If detailed information has timestamp, we use that for display
                # User request: "2026-01-25 12:23:02" (Last Status)
                
                onu_obj = {
                    'sn': sn,
                    'interface_id': index,
                    'interface_name': decode_zte_index(index),
                    'name': full_name, # Use the one that had the info
                    'cid': cid,
                    'description': customer_name, # Extracted Name
                    'phase_state': final_status_text, # "ONU is currently online" / "Power fail"
                    'last_down_cause': cause_text,
                    'last_online': last_time_str,
                    'last_status_at': last_status_at, # New datetime field
                    'rx_power': rx_power,
                    'status_text': last_time_str,
                    'odp_code': odp,
                    'raw_name': name_raw,
                    'raw_desc': descr_raw
                }
                
                # Adjustment based on user request "Last Status ... artinya ambil 2026-01-25 12:23:02"
                # It seems he wants the TIMESTAMP to be the main "Last Status" value or just available.
                # In the model we added `last_status_at`, so we are good.
                
                processed_list.append(onu_obj)
                
            return processed_list

        except Exception as e:
            print(f"[{olt['name']}] Sync Error: {e}")
            return []

    def get_onu_details(self, serial_number, progress_callback=None):
        """Get ONU details - database first, then cache, then SNMP."""
        if not self.enabled:
            return {"success": False, "message": "No OLT configured"}
        
        sn_clean = serial_number.replace(":", "").replace("-", "").upper()
        
        # 1. Check Database (INSTANT!) - Persistent cache
        try:
            from backend.database import search_onu_by_sn
            db_result = search_onu_by_sn(sn_clean)
            if db_result:
                print(f"  ⚡ Database hit for {sn_clean}")
                result = db_result.copy()
                result["from_database"] = True
                result["success"] = True
                return result
        except Exception as e:
            print(f"  ⚠️ Database search error: {e}")
        
        # 2. Check Memory Cache (Fast) - Transient cache
        with self._cache_lock:
            if sn_clean in self._cache:
                result = self._cache[sn_clean].copy()
                result["from_cache"] = True
                return result
            
            # Partial match checks...
            for cached_sn, data in self._cache.items():
                if sn_clean in cached_sn or cached_sn in sn_clean:
                    result = data.copy()
                    result["from_cache"] = True
                    return result
        
        # 3. Cache miss - Live SNMP Search (Slow)
        print(f"  🔍 Searching OLTs for {serial_number}...")
        start = time.time()
        
        result = asyncio.run(self._search_all_olts_parallel(serial_number, progress_callback))
        
        elapsed = time.time() - start
        print(f"  ⏱️ Search took {elapsed:.2f}s")
        
        # Cache result if found
        if result.get("success"):
            with self._cache_lock:
                self._cache[sn_clean] = result.copy()
                # Update hit count for this OLT
                olt_name = result.get('olt_name', '')
                if olt_name:
                    self._olt_hit_count[olt_name] = self._olt_hit_count.get(olt_name, 0) + 1
                self._save_cache()
        
        return result
    
    def search_by_cid(self, cid):
        """
        Search ONU by CID/PPPoE username.
        Searches through all OLTs by matching CID in ONU name.
        Returns OLT data if found, even if device not in ACS.
        """
        if not self.enabled:
            return {"success": False, "message": "No OLT configured"}
        
        cid_clean = cid.strip()
        
        # Check cache first - look for CID in customer_name or onu_name
        with self._cache_lock:
            for cached_sn, data in self._cache.items():
                onu_name = data.get("onu_name", "")
                if cid_clean in onu_name:
                    result = data.copy()
                    result["from_cache"] = True
                    return result
        
        # Cache miss - search OLTs by name
        print(f"  🔍 Searching OLTs by CID: {cid}...")
        start = time.time()
        
        result = asyncio.run(self._search_all_olts_by_name(cid_clean))
        
        elapsed = time.time() - start
        print(f"  ⏱️ CID search took {elapsed:.2f}s")
        
        # Cache result if found (use onu_name as key for CID-based searches)
        if result.get("success"):
            # Try to extract SN from the result for caching
            onu_name = result.get("onu_name", "")
            cache_key = onu_name if onu_name else f"CID_{cid_clean}"
            with self._cache_lock:
                self._cache[cache_key] = result.copy()
                self._save_cache()
        
        return result
    
    def get_cache_stats(self):
        """Get cache statistics."""
        with self._cache_lock:
            return {
                "count": len(self._cache),
                "olts": len(self.olts)
            }
    
    def get_olt_count(self):
        return len(self.olts)
    
    def get_olt_list(self):
        return [o['name'] for o in self.olts]
    
    def force_sync(self):
        """Not implemented - on-demand only."""
        return {"success": True, "message": "On-demand mode - no sync needed", "count": len(self._cache)}
    
    def clear_cache(self):
        """Clear all cache."""
        with self._cache_lock:
            self._cache = {}
            self._save_cache()
        return {"success": True, "message": "Cache cleared"}

    async def _sync_single_olt(self, olt, total_synced_counter, errors):
        """Async task to sync one OLT"""
        import time
        from backend.database import get_olt_db_id, upsert_onu
        
        try:
            olt_start = time.time()
            
            # Get OLT ID (Sync DB call, but fast)
            olt_id = get_olt_db_id(olt['name'])
            if not olt_id:
                print(f"  ⚠️ {olt['name']}: Not in database, skipping")
                return
            
            # Fetch ONUs (Async SNMP)
            results = await self._bulk_walk_all_onus(olt)
            
            if results:
                # Batch upsert ONUs (Single Transaction)
                from backend.database import batch_upsert_onus
                success = batch_upsert_onus(olt_id, results)
                
                count = len(results)
                olt_duration = int((time.time() - olt_start) * 1000)
                total_synced_counter['count'] += count
                print(f"  📊 Synced {count} ONUs from [{olt['name']}] in {olt_duration}ms")
            else:
                print(f"  ⚠️ {olt['name']}: No results or connection failed")
                
        except Exception as e:
            errors.append(f"{olt['name']}: {str(e)}")
            print(f"  ❌ {olt['name']}: Error - {e}")

    def sync_to_database(self):
        """
        Sync all OLTs to database for instant search.
        PARALLELIZED VERSION for high performance.
        """
        if not self.enabled:
            return {"success": False, "message": "No OLT configured"}
        
        # Import here to avoid circular imports
        from backend.database import init_db, seed_olts_from_env, get_onu_count
        
        # Ensure database is initialized
        init_db()
        seed_olts_from_env()
        
        total_synced_counter = {'count': 0}
        errors = []
        start_time = time.time()
        
        print(f"\n🚀 STARTING PARALLEL SYNC for {len(self.olts)} OLTs...")
        
        async def run_parallel_sync():
            # Warm up MIBs/SNMP engine with a sequential single OLT sync
            # This prevents "MibNotFoundError" race conditions in pysnmp during parallel execution
            remaining_olts = self.olts
            
            if self.olts:
                print("  🔥 Warming up SNMP engine (Syncing 1st OLT sequentially)...")
                first_olt = self.olts[0]
                await self._sync_single_olt(first_olt, total_synced_counter, errors)
                remaining_olts = self.olts[1:]
            
            tasks = []
            # Commit reduced from unlimited to 5 concurrent OLTs to prevent "Too many open files"
            sem = asyncio.Semaphore(5) 
            
            async def sem_task(olt):
                async with sem:
                    await self._sync_single_olt(olt, total_synced_counter, errors)

            for olt in remaining_olts:
                tasks.append(sem_task(olt))
            
            if tasks:
                await asyncio.gather(*tasks)

        # Run the async loop
        asyncio.run(run_parallel_sync())
        
        total_duration = time.time() - start_time
        db_count = get_onu_count()
        
        print(f"\n✅ Parallel sync complete: {total_synced_counter['count']} ONUs synced in {total_duration:.1f}s")
        print(f"   Database now has {db_count} total ONUs indexed\n")
        
        return {
            "success": True,
            "synced": total_synced_counter['count'],
            "db_total": db_count,
            "duration_seconds": total_duration,
            "errors": errors
        }
    
    def start_background_sync(self, interval_minutes=5):
        """
        Start background sync thread that runs periodically.
        Syncs all OLTs to database for instant search.
        """
        import threading
        
        def sync_loop():
            # Initial sync on startup
            print("\n🚀 Starting initial OLT sync to database...")
            self.sync_to_database()
            
            # Periodic sync
            while True:
                time.sleep(interval_minutes * 60)
                print(f"\n⏰ Periodic sync triggered (every {interval_minutes} min)")
                self.sync_to_database()
        
        thread = threading.Thread(target=sync_loop, daemon=True)
        thread.start()
        print(f"  🔄 Background sync thread started (interval: {interval_minutes} min)")
        return thread

