"""
GenieACS REST API Client
Wrapper untuk komunikasi dengan GenieACS via NBI (Northbound Interface) port 7557
"""

import os
import json
import requests
from urllib.parse import quote
from datetime import datetime, timedelta
from dotenv import load_dotenv

load_dotenv()

class GenieACSClient:
    def __init__(self):
        self.base_url = os.getenv('GENIEACS_URL', 'http://103.217.209.100:7557')
        self.username = os.getenv('GENIEACS_USERNAME', '')
        self.password = os.getenv('GENIEACS_PASSWORD', '')
        self.session = requests.Session()
        # Set default timeout for the session if possible, or we must pass it to every call
        # Adapter with timeouts is safer
        adapter = requests.adapters.HTTPAdapter(max_retries=1)
        self.session.mount('http://', adapter)
        self.session.mount('https://', adapter)
        self.timeout = 5 # Default 5s timeout for all API calls
        
        if self.username and self.password:
            self.session.auth = (self.username, self.password)
        
        self.session.headers.update({
            'Content-Type': 'application/json'
        })
    
    def test_connection(self):
        """Test connection to GenieACS API"""
        try:
            response = self.session.get(f"{self.base_url}/devices/?limit=1", timeout=5)
            if response.status_code == 200:
                return {"success": True, "message": "Connected to GenieACS"}
            else:
                return {"success": False, "message": f"HTTP {response.status_code}"}
        except Exception as e:
            return {"success": False, "message": str(e)}
    
    def search_device(self, serial_number):
        """
        Search device by Serial Number (SN ONT)
        Returns list of matching devices
        Optimized: uses exact match first (fast), then regex fallback (slow)
        """
        try:
            # Method 1: Exact match on _deviceId._SerialNumber (FASTEST)
            query = json.dumps({
                "_deviceId._SerialNumber": serial_number
            })
            
            encoded_query = quote(query)
            url = f"{self.base_url}/devices/?query={encoded_query}"
            response = self.session.get(url, timeout=5)
            
            if response.status_code == 200:
                devices = response.json()
                if devices:
                    return {"success": True, "devices": devices}
            
            # Method 2: Case insensitive exact match on SN
            query = json.dumps({
                "_deviceId._SerialNumber": {"$regex": f"^{serial_number}$", "$options": "i"}
            })
            
            encoded_query = quote(query)
            url = f"{self.base_url}/devices/?query={encoded_query}"
            response = self.session.get(url, timeout=5)
            
            if response.status_code == 200:
                devices = response.json()
                if devices:
                    return {"success": True, "devices": devices}
            
            # Method 3: Search by _id ending with SN (handles URL-encoded IDs)
            # Format: OUI-ProductClass-SN (e.g., 505B1D-FD512XW%2DR460-CDTC1DFCC774)
            query = json.dumps({
                "_id": {"$regex": f"{serial_number}$", "$options": "i"}
            })
            
            encoded_query = quote(query)
            url = f"{self.base_url}/devices/?query={encoded_query}"
            response = self.session.get(url, timeout=10)
            
            if response.status_code == 200:
                devices = response.json()
                if devices:
                    return {"success": True, "devices": devices}
            
            # Method 4: Partial match on _id (handles various OUI prefixes)
            query = json.dumps({
                "_id": {"$regex": serial_number, "$options": "i"}
            })
            
            encoded_query = quote(query)
            url = f"{self.base_url}/devices/?query={encoded_query}"
            response = self.session.get(url, timeout=10)
            
            if response.status_code == 200:
                devices = response.json()
                return {"success": True, "devices": devices}
            else:
                return {"success": False, "message": f"HTTP {response.status_code}", "devices": []}
        except requests.exceptions.Timeout:
            return {"success": False, "message": "Search timeout - try shorter SN or PPPoE search", "devices": []}
        except Exception as e:
            return {"success": False, "message": str(e), "devices": []}
    
    def search_by_pppoe(self, pppoe_username):
        """
        Search device by PPPoE username (CID)
        """
        try:
            # Search in common PPPoE parameter locations
            query = json.dumps({
                "$or": [
                    {"InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1.WANPPPConnection.1.Username._value": {"$regex": pppoe_username, "$options": "i"}},
                    {"InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1.WANPPPConnection.2.Username._value": {"$regex": pppoe_username, "$options": "i"}},
                    {"InternetGatewayDevice.WANDevice.1.WANConnectionDevice.2.WANPPPConnection.1.Username._value": {"$regex": pppoe_username, "$options": "i"}},
                    # Add VirtualParameters for robust searching (common in C-Data/ZTE)
                    {"VirtualParameters.pppoeUsername._value": {"$regex": pppoe_username, "$options": "i"}}
                ]
            })
            
            encoded_query = quote(query)
            url = f"{self.base_url}/devices/?query={encoded_query}"
            response = self.session.get(url, timeout=10)
            
            if response.status_code == 200:
                return {"success": True, "devices": response.json()}
            else:
                return {"success": False, "message": f"HTTP {response.status_code}", "devices": []}
        except Exception as e:
            return {"success": False, "message": str(e), "devices": []}
    
    def get_device_info(self, device_id):
        """
        Get detailed device information
        GenieACS NBI requires query approach, not direct path
        """
        try:
            # Use query with exact _id match
            query = json.dumps({"_id": device_id})
            encoded_query = quote(query)
            url = f"{self.base_url}/devices/?query={encoded_query}"
            response = self.session.get(url, timeout=10)
            
            if response.status_code == 200:
                devices = response.json()
                if devices and len(devices) > 0:
                    return {"success": True, "device": devices[0]}
                else:
                    return {"success": False, "message": "Device not found"}
            else:
                return {"success": False, "message": f"HTTP {response.status_code}"}
        except Exception as e:
            return {"success": False, "message": str(e)}
    
    def _detect_wifi_paths(self, device):
        """
        Dynamically detect WiFi paths for 2.4GHz and 5GHz based on active channels/SSIDs.
        Essential for mixed vendors (ZTE vs C-Data) where indexes differ.
        Enhanced for C-Data FD512XW and similar models.
        """
        paths = {
            "2.4GHz": None,
            "5GHz": None
        }
        
        all_wlan_configs = []  # Collect all found WLAN configurations
        
        try:
            lan = device.get("InternetGatewayDevice", {}).get("LANDevice", {})
            
            # Iterate through all LANDevice entries
            for lid, ldata in lan.items():
                if not isinstance(ldata, dict):
                    continue
                    
                wlan = ldata.get("WLANConfiguration", {})
                
                for wid, wconfig in wlan.items():
                    # Skip non-dict items (like _value or _object metadata)
                    if not isinstance(wconfig, dict): 
                        continue
                    
                    path = f"InternetGatewayDevice.LANDevice.{lid}.WLANConfiguration.{wid}"
                    channel = self._get_value(wconfig, "Channel")
                    ssid = self._get_value(wconfig, "SSID")
                    radio_enabled = self._get_value(wconfig, "RadioEnabled")
                    
                    # Collect this config for potential fallback
                    all_wlan_configs.append({
                        "path": path,
                        "channel": channel,
                        "ssid": ssid,
                        "enabled": radio_enabled,
                        "lid": lid,
                        "wid": wid
                    })
                    
                    # Primary detection: Based on Channel
                    try:
                        ch = int(channel) if channel else 0
                        if ch > 14:
                            # Must be 5GHz (channels 36, 40, etc.)
                            if not paths["5GHz"]:
                                paths["5GHz"] = path
                        elif ch > 0:
                            # Must be 2.4GHz (channels 1-14)
                            if not paths["2.4GHz"]:
                                paths["2.4GHz"] = path
                    except:
                        pass
                    
                    # Secondary detection: Based on SSID name
                    if ssid:
                        ssid_upper = ssid.upper()
                        if ("5G" in ssid_upper or "_5G" in ssid_upper) and not paths["5GHz"]:
                            paths["5GHz"] = path
                        elif not paths["2.4GHz"] and "5G" not in ssid_upper:
                            # Assume 2.4GHz if no 5G indicator and 2.4GHz not yet found
                            if not paths["2.4GHz"]:
                                paths["2.4GHz"] = path
            
            # Fallback 1: Use standard index-based paths if they exist
            if not paths["2.4GHz"] and "1" in lan:
                wlan1 = lan["1"].get("WLANConfiguration", {})
                if "1" in wlan1 and isinstance(wlan1.get("1"), dict):
                    paths["2.4GHz"] = "InternetGatewayDevice.LANDevice.1.WLANConfiguration.1"
            
            if not paths["5GHz"] and "1" in lan:
                wlan1 = lan["1"].get("WLANConfiguration", {})
                # C-Data typically uses index 5 for 5GHz - but VERIFY the channel is actually 5GHz
                if "5" in wlan1 and isinstance(wlan1.get("5"), dict):
                    ch5 = self._get_value(wlan1["5"], "Channel")
                    try:
                        if ch5 and int(ch5) > 14:  # Only assign if channel confirms it's 5GHz
                            paths["5GHz"] = "InternetGatewayDevice.LANDevice.1.WLANConfiguration.5"
                    except:
                        pass
                # Some models use index 2 for 5GHz - but VERIFY channel first
                if not paths["5GHz"] and "2" in wlan1 and isinstance(wlan1.get("2"), dict):
                    ch2 = self._get_value(wlan1["2"], "Channel")
                    try:
                        if ch2 and int(ch2) > 14:  # Only assign if channel confirms it's 5GHz
                            paths["5GHz"] = "InternetGatewayDevice.LANDevice.1.WLANConfiguration.2"
                    except:
                        pass
            
            # Fallback 2: If still no paths found, use first available configs
            if not paths["2.4GHz"] and all_wlan_configs:
                # Use first config that has SSID
                for cfg in all_wlan_configs:
                    if cfg["ssid"]:
                        paths["2.4GHz"] = cfg["path"]
                        break
                # If still nothing, just use the very first one
                if not paths["2.4GHz"] and all_wlan_configs:
                    paths["2.4GHz"] = all_wlan_configs[0]["path"]
            
            # Fallback 3: For 5GHz, look for higher index WLANConfigs
            if not paths["5GHz"] and len(all_wlan_configs) > 1:
                # Use a config with index >= 5 or second available
                for cfg in all_wlan_configs:
                    try:
                        wid_int = int(cfg["wid"])
                        if wid_int >= 5 and cfg["path"] != paths["2.4GHz"]:
                            paths["5GHz"] = cfg["path"]
                            break
                    except:
                        pass
                        
        except Exception as e:
            print(f"Error detecting WiFi paths: {e}")
            pass
        
        return paths

    def get_wifi_params(self, device_id):
        """
        Extract WiFi parameters from device data
        """
        result = self.get_device_info(device_id)
        if not result.get("success"):
            return result
        
        device = result.get("device", {})
        
        # GenieACS stores device ID info in _deviceId
        device_id_info = device.get("_deviceId", {})
        
        # Detect correct paths
        wifi_paths = self._detect_wifi_paths(device)
        path_24 = wifi_paths["2.4GHz"]
        path_5 = wifi_paths["5GHz"]
        
        # Get PPPoE status from WANDevice
        pppoe_status = self._get_pppoe_status(device)
        
        # Get network info (IP addresses)
        network_info = self._get_network_info(device)
        
        # Get optical info (PON/redaman)
        optical_info = self._get_optical_info(device)
        
        # Get device uptime and last inform
        device_uptime = self._get_param_value(device, "InternetGatewayDevice.DeviceInfo.UpTime")
        last_inform = device.get("_lastInform", "")
        
        # Calculate Online/Offline Status
        is_online = False
        status_text = "Offline"
        
        if last_inform:
            try:
                # Handle 'Z' -> +00:00 for compatibility
                # GenieACS timestamp: 2026-01-12T10:20:54.432Z
                ts_str = last_inform.replace("Z", "+00:00")
                last_seen_dt = datetime.fromisoformat(ts_str)
                
                # Ensure UTC comparison
                if last_seen_dt.tzinfo is None:
                    now = datetime.now()
                else:
                    now = datetime.now(last_seen_dt.tzinfo)
                
                # Check if last seen within 5 minutes (300 seconds)
                diff = now - last_seen_dt
                if diff.total_seconds() < 300:
                    is_online = True
                    status_text = "Online"
            except Exception as e:
                print(f"Error parsing date: {e}")
        
        # CLEAR STALE DATA IF OFFLINE -- DISABLED
        # User Request: Show last known status even if device hasn't informed recently.
        # if not is_online:
            # We preserve pppoe_status, network_info, and optical_info even if offline
            # to prevent "Internet Off" false positives for non-informing modems.
            # pass
        
        # Extract WiFi configuration
        wifi_config = {
            "device_id": device_id,
            "product_class": device_id_info.get("_ProductClass", "Unknown"),
            "serial_number": device_id_info.get("_SerialNumber", ""),
            "manufacturer": device_id_info.get("_Manufacturer", ""),
            "device_uptime": device_uptime,
            "last_inform": last_inform,
            "status": status_text,
            "is_online": is_online,
            "pppoe": pppoe_status,
            "network": network_info,
            "optical": optical_info,
            "wifi_paths": wifi_paths, 
            "wifi_24ghz": {
                "ssid": self._get_param_value(device, f"{path_24}.SSID"),
                "channel": self._get_param_value(device, f"{path_24}.Channel"),
                "enabled": self._get_param_value(device, f"{path_24}.RadioEnabled"),
                "connected_devices": 0 if not is_online else self._get_param_value(device, f"{path_24}.TotalAssociations")
            },
            "wifi_5ghz": {
                "ssid": self._get_param_value(device, f"{path_5}.SSID"),
                "channel": self._get_param_value(device, f"{path_5}.Channel"),
                "enabled": self._get_param_value(device, f"{path_5}.RadioEnabled"),
                "connected_devices": 0 if not is_online else self._get_param_value(device, f"{path_5}.TotalAssociations")
            }
        }
        
        return {"success": True, "wifi_config": wifi_config}
    
    def _get_pppoe_status(self, device):
        """
        Extract PPPoE/IP connection status from WANDevice
        Recursively searches for active connection
        """
        candidates = []
        
        try:
            # Handle multiple WANDevice entries (WANDevice.1, WANDevice.2, etc)
            wan_devices = device.get("InternetGatewayDevice", {}).get("WANDevice", {})
            
            for wan_id, wan_data in wan_devices.items():
                if not isinstance(wan_data, dict): continue
                
                # Check WANConnectionDevice
                conn_devices = wan_data.get("WANConnectionDevice", {})
                for conn_id, conn_data in conn_devices.items():
                    if not isinstance(conn_data, dict): continue
                    
                    # Check both PPP and IP connections
                    for conn_type in ["WANPPPConnection", "WANIPConnection"]:
                        connections = conn_data.get(conn_type, {})
                        for idx, data in connections.items():
                            if not isinstance(data, dict): continue
                            
                            status = self._get_value(data, "ConnectionStatus")
                            uptime = self._get_value(data, "Uptime")
                            username = self._get_value(data, "Username")
                            name = self._get_value(data, "Name")
                            
                            # Skip if absolutely no data
                            if not status and not uptime and not username:
                                continue
                            
                            # Infer status from uptime if status is missing or generic
                            # If uptime > 0, the connection is definitely active
                            inferred_status = status
                            if uptime and int(uptime) > 0:
                                if not status or status == "N/A" or status == "Unconfigured":
                                    inferred_status = "Connected"
                                elif status.lower() == "up": # ZTE sometimes uses "Up"
                                    inferred_status = "Connected"
                                
                            candidate = {
                                "status": inferred_status or "N/A",
                                "uptime": uptime,
                                "username": username or name or "",
                                "type": "PPP" if "PPP" in conn_type else "IP"
                            }
                            candidates.append(candidate)
                            
        except Exception as e:
            print(f"Error parsing PPPoE status: {e}")
            pass
            
        # Select best candidate
        # 1. Connected status
        # 2. Has uptime > 0
        # 3. Has username
        
        connected = [c for c in candidates if c["status"] == "Connected"]
        if connected:
            # Pick one with longest uptime
            connected.sort(key=lambda x: int(x["uptime"] or 0), reverse=True)
            return connected[0]
            
        has_uptime = [c for c in candidates if c["uptime"] and int(c["uptime"]) > 0]
        if has_uptime:
            has_uptime.sort(key=lambda x: int(x["uptime"] or 0), reverse=True)
            return has_uptime[0]
            
        if candidates:
            return candidates[0]
            
        return {"status": "Unknown", "uptime": None, "username": ""}
    
    def _get_network_info(self, device):
        """
        Extract network IP information from WANDevice
        Returns PPPoE IP/Gateway and Management IP
        """
        result = {
            "pppoe_ip": None,
            "pppoe_gateway": None,
            "management_ip": None,
            "management_gateway": None,
            "management_type": None  # "Static" or "DHCP"
        }
        
        try:
            wan_devices = device.get("InternetGatewayDevice", {}).get("WANDevice", {})
            
            for wid, wdata in wan_devices.items():
                if not isinstance(wdata, dict):
                    continue
                    
                wan_conns = wdata.get("WANConnectionDevice", {})
                for wcid, wcdata in wan_conns.items():
                    if not isinstance(wcdata, dict):
                        continue
                    
                    # Check WANIPConnection (typically management/static)
                    ip_conns = wcdata.get("WANIPConnection", {})
                    for iid, idata in ip_conns.items():
                        if not isinstance(idata, dict):
                            continue
                        
                        ip = self._get_value(idata, "ExternalIPAddress")
                        gateway = self._get_value(idata, "DefaultGateway")
                        name = self._get_value(idata, "Name") or ""
                        addr_type = self._get_value(idata, "AddressingType")
                        
                        if ip and ip != "0.0.0.0":
                            # This is management IP (not PPPoE)
                            result["management_ip"] = ip
                            result["management_gateway"] = gateway
                            result["management_type"] = "Static" if "static" in name.lower() or addr_type == "Static" else "DHCP"
                    
                    # Check WANPPPConnection (PPPoE)
                    ppp_conns = wcdata.get("WANPPPConnection", {})
                    for pid, pdata in ppp_conns.items():
                        if not isinstance(pdata, dict):
                            continue
                        
                        ip = self._get_value(pdata, "ExternalIPAddress")
                        gateway = self._get_value(pdata, "DefaultGateway") or self._get_value(pdata, "RemoteIPAddress")
                        
                        if ip and ip != "0.0.0.0":
                            result["pppoe_ip"] = ip
                            result["pppoe_gateway"] = gateway
                            
        except Exception as e:
            print(f"Error parsing network info: {e}")
            
        return result
    
    
    def _get_optical_info(self, device):
        """
        Extract optical signal info (RX/TX Power)
        Handles ZTE/C-Data raw value conversion
        """
        try:
            wan = device.get("InternetGatewayDevice", {}).get("WANDevice", {})
            
            # Common paths for ZTE, C-Data and others
            # Order matters: more specific paths first
            paths = [
                "X_CT-COM_GponInterfaceConfig",  # C-Data primary path
                "X_ZTE-COM_WANPONInterfaceConfig", 
                "X_ZTE-COM_PONInfo",
                "X_ZTE-COM_GponInterfaceConfig",
                "X_CT-COM_PONInfo",
                "X_HW_PONInfo"
            ]
            
            # Also search in DeviceInfo (common for some C-Data/XPON variants)
            device_info = device.get("InternetGatewayDevice", {}).get("DeviceInfo", {})
            if device_info:
                # X_CT-COM_Monitor is often where it hides
                if "X_CT-COM_Monitor" in device_info:
                    monitor = device_info["X_CT-COM_Monitor"]
                    # Usually under ReliabilityInfo or OpticalTransceiver
                    possible_subs = ["ReliabilityInfo", "OpticalTransceiver", "Monitor"]
                    for sub in possible_subs:
                        if sub in monitor:
                            info = monitor[sub]
                            rx_raw = self._get_value(info, "RXPower")
                            temp_raw = self._get_value(info, "Temperature") or self._get_value(info, "TransceiverTemperature")
                            
                            rx = self._convert_optical_power(rx_raw)
                            temp = self._convert_temperature(temp_raw)
                            
                            if rx or temp:
                                return {
                                    "rx_power": rx,
                                    "tx_power": self._convert_optical_power(self._get_value(info, "TXPower")),
                                    "temp": temp,
                                    "rx_power_raw": rx_raw,
                                    "source": f"DeviceInfo.X_CT-COM_Monitor.{sub}"
                                }
                                
                    # Sometimes directly in Monitor
                    rx_raw = self._get_value(monitor, "RXPower")
                    if rx_raw:
                        return {
                            "rx_power": self._convert_optical_power(rx_raw),
                            "tx_power": self._convert_optical_power(self._get_value(monitor, "TXPower")),
                            "temp": self._convert_temperature(self._get_value(monitor, "Temperature")),
                            "rx_power_raw": rx_raw,
                            "source": "DeviceInfo.X_CT-COM_Monitor"
                        }
            
            for wid, wdata in wan.items():
                if not isinstance(wdata, dict): continue
                
                for path in paths:
                    if path in wdata:
                        info = wdata[path]
                        rx_raw = self._get_value(info, "RXPower")
                        tx_raw = self._get_value(info, "TXPower")
                        temp_raw = self._get_value(info, "TransceiverTemperature")
                        
                        # Convert optical power (ZTE sometimes uses different formats)
                        rx = self._convert_optical_power(rx_raw)
                        tx = self._convert_optical_power(tx_raw)
                        
                        # Convert temperature (ZTE uses raw format / 256)
                        temp = self._convert_temperature(temp_raw)
                        
                        if rx or tx or temp or rx_raw or temp_raw:
                            return {
                                "rx_power": rx,
                                "tx_power": tx,
                                "temp": temp,
                                "rx_power_raw": rx_raw,  # Raw value for reference
                                "tx_power_raw": tx_raw,
                                "source": path
                            }
        except:
            pass
            
        return None
    
    def _convert_optical_power(self, raw_value):
        """
        Convert raw optical power to dBm.
        
        Handles multiple formats:
        1. C-Data: String with unit like "-21.804561 dBm" or "-21.804561  dBm"
        2. ZTE: Already in dBm (e.g., -23.66)
        3. ZTE raw format: Integer that needs conversion (e.g., 116)
           Formula: For values like 116, it may be mW*10000, convert using 10*log10(val/10000)
        """
        import math
        
        if raw_value is None:
            return None
        try:
            # Handle string values (C-Data often returns "value dBm" format)
            if isinstance(raw_value, str):
                # Remove "dBm" suffix and extra spaces
                cleaned = raw_value.lower().replace('dbm', '').strip()
                val = float(cleaned)
            else:
                val = float(raw_value)
            
            # Case 1: Already in valid dBm range (-50 to +10)
            if -50 <= val <= 10:
                return round(val, 2)
            
            # Case 2: Raw integer format from ZTE (like 116, 200, etc.)
            # These are typically power in microwatts or scaled units
            # Try common conversion formulas
            if val > 10:
                # Method 1: val is in units of 0.01 dBm (common in TR-069)
                # e.g., 116 = 1.16 dBm (doesn't make sense for RX)
                
                # Method 2: val is linear power, need to convert to dBm
                # 10 * log10(val / 10000) - typical for mW*10000 scale
                # e.g., 116 -> 10*log10(116/10000) = 10*log10(0.0116) = -19.35 dBm
                try:
                    if val > 0:
                        converted = 10 * math.log10(val / 10000)
                        if -50 <= converted <= 10:
                            return round(converted, 2)
                except:
                    pass
                
                # Method 3: val is in units of 0.001 dBm
                # e.g., 116 could mean 0.116 (doesn't match RX range)
                
                # Method 4: val needs /100 (some devices report in 0.01 units)
                divided = val / 100
                if -50 <= divided <= 10:
                    return round(divided, 2)
            
            # For unknown formats, return None (will show raw value in UI)
            return None
        except:
            return None
    
    def _convert_temperature(self, raw_value):
        """
        Convert raw temperature to Celsius.
        ZTE modems typically report as raw_value / 256
        """
        if raw_value is None:
            return None
        try:
            val = float(raw_value)
            # If value is unreasonably high, it's likely raw format
            if val > 100:
                # ZTE uses / 256 format
                converted = val / 256.0
                if 0 <= converted <= 100:  # Reasonable temp range
                    return round(converted, 1)
            elif 0 <= val <= 100:
                # Already in Celsius
                return round(val, 1)
            return None
        except:
            return None

    def _get_param_value(self, device, param_path):
        """
        Helper to extract parameter value from device data
        GenieACS stores values in format: {"_value": actual_value, "_timestamp": ...}
        """
        try:
            parts = param_path.split(".")
            current = device
            for part in parts:
                if isinstance(current, dict) and part in current:
                    current = current[part]
                else:
                    return None
            
            if isinstance(current, dict) and "_value" in current:
                return current["_value"]
            return current
        except:
            return None
    
    def set_wifi_channel(self, device_id, channel_24ghz=None, channel_5ghz=None):
        """
        Set WiFi channel via TR-069
        Creates a task to set parameter values
        """
        try:
            # First detect paths
            device = self.get_device_info(device_id)
            if not device.get("success"):
                 return device
                 
            paths = self._detect_wifi_paths(device.get("device", {}))
            path_24 = paths["2.4GHz"]
            path_5 = paths["5GHz"]
        
            parameter_values = []
            
            if channel_24ghz is not None and path_24:
                # Disable AutoChannelEnable first (fixes C-Data lock)
                parameter_values.append([
                    f"{path_24}.AutoChannelEnable",
                    "false",
                    "xsd:boolean"
                ])
                parameter_values.append([
                    f"{path_24}.Channel",
                    str(int(channel_24ghz)),
                    "xsd:unsignedInt"
                ])
            
            if channel_5ghz is not None and path_5:
                # Disable AutoChannelEnable first
                parameter_values.append([
                    f"{path_5}.AutoChannelEnable",
                    "false",
                    "xsd:boolean"
                ])
                parameter_values.append([
                    f"{path_5}.Channel",
                    str(int(channel_5ghz)),
                    "xsd:unsignedInt"
                ])
            
            if not parameter_values:
                return {"success": False, "message": "No channels specified"}
            
            # Create setParameterValues task
            task = {
                "name": "setParameterValues",
                "parameterValues": parameter_values
            }
            
            encoded_id = quote(device_id)
            url = f"{self.base_url}/devices/{encoded_id}/tasks?connection_request"
            
            response = self.session.post(url, json=task, timeout=30)
            
            if response.status_code in [200, 202]:
                task_result = response.json() if response.text else {}
                return {
                    "success": True, 
                    "message": "Channel optimization task created",
                    "task": task_result
                }
            else:
                return {"success": False, "message": f"HTTP {response.status_code}: {response.text}"}
        except Exception as e:
            return {"success": False, "message": str(e)}
    
    def set_wifi_password(self, device_id, password, band="24ghz"):
        """
        Set WiFi password via TR-069 with dynamic path detection
        Sets both PreSharedKey and KeyPassphrase for C-Data/ZTE compatibility
        band: "24ghz" or "5ghz"
        """
        try:
            if len(password) < 8:
                return {"success": False, "message": "Password must be at least 8 characters"}
            
            # 1. Get current device config to detect paths
            device_info = self.get_device_info(device_id)
            if not device_info.get("success"):
                return {"success": False, "message": "Could not fetch device info"}
            
            device = device_info.get("device", {})
            
            # 2. Detect correct paths
            paths = self._detect_wifi_paths(device)
            path_24 = paths["2.4GHz"]
            path_5 = paths["5GHz"]
            
            # 3. Select base path based on band
            if band == "5ghz":
                if not path_5 or "WLANConfiguration" not in str(path_5):
                    return {"success": False, "message": "5GHz band not detected on this device"}
                base_path = path_5
            else:
                if not path_24:
                    return {"success": False, "message": "2.4GHz band not detected"}
                base_path = path_24
            
            # 4. Create task with KeyPassphrase
            # KeyPassphrase is directly at the WLANConfiguration level (e.g., WLANConfiguration.1.KeyPassphrase)
            # PreSharedKey is an object container (PreSharedKey.1.KeyPassphrase), not a string
            # Some modems also have PreSharedKey.1.KeyPassphrase - we try both paths
            parameter_values = [
                [f"{base_path}.KeyPassphrase", password, "xsd:string"],
                [f"{base_path}.PreSharedKey.1.KeyPassphrase", password, "xsd:string"]
            ]
            
            task = {
                "name": "setParameterValues",
                "parameterValues": parameter_values
            }
            
            encoded_id = quote(device_id)
            url = f"{self.base_url}/devices/{encoded_id}/tasks?connection_request"
            
            response = self.session.post(url, json=task, timeout=30)
            
            if response.status_code in [200, 202]:
                return {"success": True, "message": f"Password change task created for {band}"}
            else:
                return {"success": False, "message": f"HTTP {response.status_code}: {response.text}"}
        except Exception as e:
            return {"success": False, "message": str(e)}
    
    def set_wifi_ssid(self, device_id, ssid, band="24ghz"):
        """
        Set WiFi SSID via TR-069 with dynamic path detection
        band: "24ghz" or "5ghz"
        """
        try:
            if not ssid or len(ssid) > 32:
                return {"success": False, "message": "SSID must be 1-32 characters"}
            
            # 1. Get current device config to detect paths
            device_info = self.get_device_info(device_id)
            if not device_info.get("success"):
                return {"success": False, "message": "Could not fetch device info"}
            
            device = device_info.get("device", {})
            
            # 2. Detect correct paths
            paths = self._detect_wifi_paths(device)
            path_24 = paths["2.4GHz"]
            path_5 = paths["5GHz"]
            
            # 3. Select parameter path based on band
            if band == "5ghz":
                if not path_5 or "WLANConfiguration" not in str(path_5):
                    return {"success": False, "message": "5GHz band not detected on this device"}
                param_path = f"{path_5}.SSID"
            else:
                if not path_24:
                    return {"success": False, "message": "2.4GHz band not detected"}
                param_path = f"{path_24}.SSID"
            
            # 4. Create task
            task = {
                "name": "setParameterValues",
                "parameterValues": [[param_path, ssid, "xsd:string"]]
            }
            
            encoded_id = quote(device_id)
            url = f"{self.base_url}/devices/{encoded_id}/tasks?connection_request"
            
            response = self.session.post(url, json=task, timeout=30)
            
            if response.status_code in [200, 202]:
                return {"success": True, "message": f"SSID change task created for {band} on {param_path}"}
            else:
                return {"success": False, "message": f"HTTP {response.status_code}: {response.text}"}
        except Exception as e:
            return {"success": False, "message": str(e)}
    
    def get_connected_devices(self, device_id):
        """
        Get list of connected WiFi devices from WLANConfiguration.AssociatedDevice
        Cross-references with Hosts table to get device hostname (e.g., "OPPO-A58", "Galaxy-A35")
        Works for C-Data, ZTE F609, and ZTE F670L.
        """
        result = self.get_device_info(device_id)
        if not result.get("success"):
            return result
        
        device = result.get("device", {})
        devices = []
        
        try:
            lan = device.get("InternetGatewayDevice", {}).get("LANDevice", {})
            
            # Step 1: Build MAC → Hostname lookup from Hosts table
            mac_to_hostname = {}
            for lid, ldata in lan.items():
                if not isinstance(ldata, dict):
                    continue
                hosts = ldata.get("Hosts", {}).get("Host", {})
                for idx, host in hosts.items():
                    if not isinstance(host, dict) or not idx.isdigit():
                        continue
                    mac = self._get_value(host, "MACAddress")
                    hostname = self._get_value(host, "HostName")
                    if mac and hostname:
                        # Normalize MAC to lowercase for matching
                        mac_to_hostname[mac.lower()] = hostname
            
            # Step 2: Get WiFi clients from AssociatedDevice
            for lid, ldata in lan.items():
                if not isinstance(ldata, dict):
                    continue
                    
                wlan = ldata.get("WLANConfiguration", {})
                for wid, wconfig in wlan.items():
                    if not isinstance(wconfig, dict):
                        continue
                    
                    # Get SSID and channel to determine band
                    ssid = self._get_value(wconfig, "SSID") or f"WLAN-{wid}"
                    channel = self._get_value(wconfig, "Channel")
                    
                    # Determine band from channel
                    try:
                        ch = int(channel) if channel else 0
                        band = "5GHz" if ch > 14 else "2.4GHz"
                    except:
                        band = "2.4GHz" if wid == "1" else "5GHz"
                    
                    # Get associated devices
                    assoc = wconfig.get("AssociatedDevice", {})
                    for aid, adata in assoc.items():
                        if not isinstance(adata, dict) or not aid.isdigit():
                            continue
                        
                        mac = self._get_value(adata, "AssociatedDeviceMACAddress")
                        ip = self._get_value(adata, "AssociatedDeviceIPAddress")
                        
                        if mac:  # Only add if MAC exists
                            # Look up hostname from Hosts table
                            hostname = mac_to_hostname.get(mac.lower(), "")
                            # Clean up hostname (some return "wlan0" or empty)
                            if not hostname or hostname.lower() in ["wlan0", "unknown", "*"]:
                                hostname = ""
                            
                            devices.append({
                                "hostname": hostname,
                                "ip": ip or "-",
                                "mac": mac,
                                "active": True,  # AssociatedDevice = active clients
                                "type": band,
                                "ssid": ssid
                            })
            
            # Sort by band then by IP
            devices.sort(key=lambda x: (x["type"] != "2.4GHz", x["ip"]))
            
        except Exception as e:
            return {"success": False, "message": str(e)}
        
        return {"success": True, "devices": devices, "count": len(devices)}
    
    def get_all_ssids(self, device_id):
        """
        Get ALL SSIDs from WLANConfiguration with connected devices per SSID.
        Unlike get_wifi_params which only returns 2 bands, this returns ALL configured SSIDs.
        """
        result = self.get_device_info(device_id)
        if not result.get("success"):
            return result
        
        device = result.get("device", {})
        ssid_list = []
        
        try:
            lan = device.get("InternetGatewayDevice", {}).get("LANDevice", {})
            
            # Build MAC → Hostname lookup from Hosts table
            mac_to_hostname = {}
            for lid, ldata in lan.items():
                if not isinstance(ldata, dict):
                    continue
                hosts = ldata.get("Hosts", {}).get("Host", {})
                for idx, host in hosts.items():
                    if not isinstance(host, dict) or not str(idx).isdigit():
                        continue
                    mac = self._get_value(host, "MACAddress")
                    hostname = self._get_value(host, "HostName")
                    if mac and hostname:
                        mac_to_hostname[mac.lower()] = hostname
            
            # Iterate all WLANConfiguration entries
            for lid, ldata in lan.items():
                if not isinstance(ldata, dict):
                    continue
                
                wlan = ldata.get("WLANConfiguration", {})
                for wid, wconfig in wlan.items():
                    if not isinstance(wconfig, dict) or not str(wid).isdigit():
                        continue
                    
                    # Get SSID properties
                    ssid = self._get_value(wconfig, "SSID") or f"WLAN-{wid}"
                    enabled = self._get_value(wconfig, "Enable")
                    channel = self._get_value(wconfig, "Channel")
                    total_assoc = self._get_value(wconfig, "TotalAssociations") or 0
                    security = self._get_value(wconfig, "BeaconType") or self._get_value(wconfig, "Standard")
                    
                    # Determine band from channel
                    try:
                        ch = int(channel) if channel else 0
                        band = "5GHz" if ch > 14 else "2.4GHz"
                    except:
                        band = "2.4GHz" if wid in ["1", "2"] else "5GHz"
                    
                    # Get connected clients for this SSID
                    clients = []
                    assoc = wconfig.get("AssociatedDevice", {})
                    for aid, adata in assoc.items():
                        if not isinstance(adata, dict) or not str(aid).isdigit():
                            continue
                        
                        mac = self._get_value(adata, "AssociatedDeviceMACAddress")
                        ip = self._get_value(adata, "AssociatedDeviceIPAddress")
                        rssi = self._get_value(adata, "X_ZTE-COM_RSSI") or self._get_value(adata, "SignalStrength")
                        
                        if mac:
                            hostname = mac_to_hostname.get(mac.lower(), "")
                            if not hostname or hostname.lower() in ["wlan0", "unknown", "*"]:
                                hostname = ""
                            
                            clients.append({
                                "mac": mac,
                                "ip": ip or "-",
                                "hostname": hostname,
                                "rssi": rssi
                            })
                    
                    # Convert enabled to boolean
                    is_enabled = enabled in [True, "true", "1", 1]
                    
                    ssid_list.append({
                        "index": wid,
                        "path": f"InternetGatewayDevice.LANDevice.{lid}.WLANConfiguration.{wid}",
                        "ssid": ssid,
                        "enabled": is_enabled,
                        "channel": channel,
                        "band": band,
                        "security": security,
                        "connected": int(total_assoc) if total_assoc else len(clients),
                        "clients": clients
                    })
            
            # Sort: enabled first, then by index
            ssid_list.sort(key=lambda x: (not x["enabled"], int(x["index"])))
            
        except Exception as e:
            return {"success": False, "message": str(e)}
        
        # Calculate totals
        total_active = sum(1 for s in ssid_list if s["enabled"])
        total_clients = sum(s["connected"] for s in ssid_list)
        
        return {
            "success": True, 
            "ssids": ssid_list, 
            "total_ssids": len(ssid_list),
            "active_ssids": total_active,
            "total_clients": total_clients
        }
    
    def _get_value(self, obj, key):
        """Helper to get _value from TR-069 format"""
        if key in obj and isinstance(obj[key], dict):
            return obj[key].get("_value")
        return None
    
    def refresh_device(self, device_id, params=None):
        """
        Trigger device to send updated values.
        Uses connection_request to force modem to connect and report fresh data.
        """
        try:
            if params is None:
                # Request ALL WLAN configurations to cover different modem types
                params = [
                    "InternetGatewayDevice.LANDevice.1.WLANConfiguration.",
                    "InternetGatewayDevice.DeviceInfo.",
                    "InternetGatewayDevice.DeviceInfo.X_CT-COM_Monitor.",
                    "InternetGatewayDevice.WANDevice."
                ]
            
            task = {
                "name": "getParameterValues",
                "parameterNames": params
            }
            
            encoded_id = quote(device_id)
            url = f"{self.base_url}/devices/{encoded_id}/tasks?connection_request"
            
            response = self.session.post(url, json=task, timeout=30)
            
            if response.status_code in [200, 202]:
                return {"success": True, "message": "Refresh requested - modem will report new data"}
            else:
                return {"success": False, "message": f"HTTP {response.status_code}"}
        except Exception as e:
            return {"success": False, "message": str(e)}
    
    def get_device_tasks(self, device_id):
        """
        Get pending tasks for a device
        """
        try:
            query = json.dumps({"device": device_id})
            encoded_query = quote(query)
            
            url = f"{self.base_url}/tasks/?query={encoded_query}"
            response = self.session.get(url)
            
            if response.status_code == 200:
                return {"success": True, "tasks": response.json()}
            else:
                return {"success": False, "message": f"HTTP {response.status_code}"}
        except Exception as e:
            return {"success": False, "message": str(e)}
    
    def optimize_and_verify(self, device_id, channel_24ghz, channel_5ghz, max_wait=45):
        """
        Set WiFi channels and verify they actually changed.
        Based on testing: device typically responds within 10-15 seconds.
        """
        import time
        
        # Step 1: Get current channels before change
        before_result = self.get_wifi_params(device_id)
        if not before_result.get("success"):
            return {"success": False, "message": "Failed to get current config", "phase": "pre-check"}
        
        current_24 = before_result["wifi_config"]["wifi_24ghz"].get("channel")
        current_5 = before_result["wifi_config"]["wifi_5ghz"].get("channel")
        
        # Determine which bands to change
        change_24 = (channel_24ghz is not None and current_24 is not None)
        change_5 = (channel_5ghz is not None and current_5 is not None)
        
        # Skip 5GHz if device doesn't have it
        if channel_5ghz is not None and current_5 is None:
            channel_5ghz = None
            change_5 = False
        
        # Check if already at target
        if change_24 and current_24 == channel_24ghz:
            change_24 = False
        if change_5 and current_5 == channel_5ghz:
            change_5 = False
            
        if not change_24 and not change_5:
            return {
                "success": True,
                "message": "Channels already at target values",
                "phase": "no-change-needed",
                "previous": {"channel_24ghz": current_24, "channel_5ghz": current_5},
                "current": {"channel_24ghz": current_24, "channel_5ghz": current_5}
            }
        
        # Step 2: Submit task with connection_request
        set_result = self.set_wifi_channel(device_id, 
            channel_24ghz if change_24 else None, 
            channel_5ghz if change_5 else None)
        if not set_result.get("success"):
            return {"success": False, "message": f"Failed to submit: {set_result.get('message')}", "phase": "submit"}
        
        # Step 3: Wait for device to respond (typically 10-15 seconds)
        # Aggressive Mode: First wait 2 seconds, then check every 1 second
        # USER REQUEST: Max 5-10 seconds total. If not verified by then, assume queued.
        time.sleep(2)
        
        start_time = time.time()
        # Reduce max_wait loop to ensure we exit within ~8-10 seconds total (including initial sleep)
        aggressive_wait = min(max_wait, 8) 
        
        while (time.time() - start_time) < aggressive_wait:
            check_result = self.get_wifi_params(device_id)
            if check_result.get("success"):
                new_24 = check_result["wifi_config"]["wifi_24ghz"].get("channel")
                new_5 = check_result["wifi_config"]["wifi_5ghz"].get("channel")
                
                # Check if target values reached
                ok_24 = (not change_24) or (new_24 == channel_24ghz)
                ok_5 = (not change_5) or (new_5 == channel_5ghz)
                
                if ok_24 and ok_5:
                    elapsed = int(time.time() - start_time) + 2
                    return {
                        "success": True,
                        "message": f"WiFi channels changed successfully in ~{elapsed}s!",
                        "phase": "verified",
                        "elapsed_seconds": elapsed,
                        "previous": {"channel_24ghz": current_24, "channel_5ghz": current_5},
                        "current": {"channel_24ghz": new_24, "channel_5ghz": new_5}
                    }
            
            time.sleep(1.0)
        
        # Timeout - get final state
        # Task was created successfully, but modem didn't respond in time
        # This is common for modems behind NAT that don't support connection_request
        # Mark as "queued" success - task will execute on next periodic inform
        final = self.get_wifi_params(device_id)
        if final.get("success"):
            f24 = final["wifi_config"]["wifi_24ghz"].get("channel")
            f5 = final["wifi_config"]["wifi_5ghz"].get("channel")
            return {
                "success": True,  # Changed from False - task WAS created
                "message": f"Task queued. Will apply on next modem inform. Current: 2.4GHz={f24}, 5GHz={f5 or 'N/A'}",
                "phase": "queued",
                "previous": {"channel_24ghz": current_24, "channel_5ghz": current_5},
                "current": {"channel_24ghz": f24, "channel_5ghz": f5}
            }
        
        return {"success": True, "message": "Task queued, pending modem response", "phase": "queued"}
    
    def _send_connection_request(self, device_id):
        """Send connection request to trigger modem to connect"""
        try:
            encoded_id = quote(device_id)
            # Just POST an empty task list with connection_request to trigger it
            url = f"{self.base_url}/devices/{encoded_id}/tasks?connection_request"
            self.session.post(url, json={"name": "getParameterValues", "parameterNames": ["InternetGatewayDevice.DeviceInfo.UpTime"]})
        except:
            pass  # Ignore errors, this is just to nudge the device
    
    def force_inform(self, device_id, temp_interval=10, restore_interval=200):
        """
        Force a specific modem to inform quickly by temporarily reducing PeriodicInformInterval.
        This is useful for CGNAT modems that can't receive connection requests.
        
        Args:
            device_id: Device ID
            temp_interval: Temporary interval in seconds (default 10)
            restore_interval: Original interval to restore after (default 200)
        
        Returns:
            Success status
        """
        try:
            # Set PeriodicInformInterval to a very short value
            task = {
                "name": "setParameterValues",
                "parameterValues": [
                    ["InternetGatewayDevice.ManagementServer.PeriodicInformInterval", str(temp_interval), "xsd:unsignedInt"]
                ]
            }
            
            encoded_id = quote(device_id)
            url = f"{self.base_url}/devices/{encoded_id}/tasks?connection_request"
            
            response = self.session.post(url, json=task)
            
            if response.status_code in [200, 202]:
                return {"success": True, "message": f"Inform interval set to {temp_interval}s. Modem will inform shortly."}
            else:
                return {"success": False, "message": f"HTTP {response.status_code}: {response.text}"}
        except Exception as e:
            return {"success": False, "message": str(e)}
    
    def restore_inform_interval(self, device_id, interval=200):
        """
        Restore PeriodicInformInterval to normal value
        """
        try:
            task = {
                "name": "setParameterValues",
                "parameterValues": [
                    ["InternetGatewayDevice.ManagementServer.PeriodicInformInterval", str(interval), "xsd:unsignedInt"]
                ]
            }
            
            encoded_id = quote(device_id)
            url = f"{self.base_url}/devices/{encoded_id}/tasks?connection_request"
            
            response = self.session.post(url, json=task)
            
            if response.status_code in [200, 202]:
                return {"success": True, "message": f"Inform interval restored to {interval}s"}
            else:
                return {"success": False, "message": f"HTTP {response.status_code}"}
        except Exception as e:
            return {"success": False, "message": str(e)}
    
    def optimize_with_force_inform(self, device_id, channel_24ghz, channel_5ghz=None, wait_time=20):
        """
        Optimize WiFi channel with forced inform for CGNAT modems.
        
        Strategy:
        1. Queue the channel change task
        2. Set PeriodicInformInterval to 10 seconds 
        3. Wait for modem to inform and execute tasks
        4. Restore interval to normal
        """
        import time
        
        # Step 1: Get current config
        before = self.get_wifi_params(device_id)
        if not before.get("success"):
            return {"success": False, "message": "Failed to get current config", "phase": "pre-check"}
        
        current_24 = before["wifi_config"]["wifi_24ghz"].get("channel")
        current_5 = before["wifi_config"]["wifi_5ghz"].get("channel")
        original_interval = 200  # Default, could be fetched from device
        
        # Step 2: Queue channel change task
        set_result = self.set_wifi_channel(device_id, channel_24ghz, channel_5ghz)
        if not set_result.get("success"):
            return {"success": False, "message": f"Failed to queue task: {set_result.get('message')}", "phase": "queue"}
        
        # Step 3: Force inform by setting short interval
        force_result = self.force_inform(device_id, temp_interval=10)
        if not force_result.get("success"):
            # Still continue, task is queued
            pass
        
        # Step 4: Wait for modem to inform and execute
        time.sleep(wait_time)
        
        # Step 5: Check if channel changed
        after = self.get_wifi_params(device_id)
        if after.get("success"):
            new_24 = after["wifi_config"]["wifi_24ghz"].get("channel")
            new_5 = after["wifi_config"]["wifi_5ghz"].get("channel")
            
            # Step 6: Restore interval
            self.restore_inform_interval(device_id, original_interval)
            
            success = (new_24 == channel_24ghz)
            return {
                "success": success,
                "message": "Channel changed successfully!" if success else "Channel not changed yet",
                "phase": "verified" if success else "pending",
                "previous": {"channel_24ghz": current_24, "channel_5ghz": current_5},
                "current": {"channel_24ghz": new_24, "channel_5ghz": new_5}
            }
        
        return {"success": False, "message": "Failed to verify", "phase": "verify-failed"}

    def reboot_device(self, device_id, timeout=30000):
        """
        Reboot modem via TR-069 Reboot RPC.
        """
        try:
            task = {"name": "reboot"}
            encoded_id = quote(device_id, safe="")
            url = f"{self.base_url}/devices/{encoded_id}/tasks?timeout={timeout}"
            
            response = self.session.post(url, json=task, timeout=60)
            
            if response.status_code in [200, 202]:
                return {
                    "success": True,
                    "message": "Reboot command sent. Modem akan restart dalam ~30 detik.",
                    "device_id": device_id
                }
            else:
                return {"success": False, "message": f"HTTP {response.status_code}: {response.text}"}
        except Exception as e:
            return {"success": False, "message": str(e)}


# Utility functions
def get_optimal_channel_24ghz(current_channel=None):
    """
    Return recommended 2.4GHz channel (non-overlapping)
    Simple rotation: 1 -> 6 -> 11 -> 1
    """
    channels = [1, 6, 11]
    if current_channel in channels:
        idx = channels.index(current_channel)
        return channels[(idx + 1) % len(channels)]
    return 1  # Default to channel 1

def get_optimal_channel_5ghz(current_channel=None):
    """
    Return recommended 5GHz channel (DFS-free)
    Simple rotation through safe channels
    """
    channels = [36, 40, 44, 48, 149, 153, 157, 161]
    if current_channel in channels:
        idx = channels.index(current_channel)
        return channels[(idx + 1) % len(channels)]
    return 36  # Default to channel 36


if __name__ == "__main__":
    # Test the client
    client = GenieACSClient()
    print("Testing GenieACS connection...")
    result = client.test_connection()
    print(json.dumps(result, indent=2))
