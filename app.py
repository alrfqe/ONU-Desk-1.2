"""
WiFi Optimizer Tool - Flask Backend (ACS + OLT SNMP Read-Only)
Tool untuk mempercepat optimasi WiFi channel modem pelanggan ISP
OLT integration is READ-ONLY via SNMP for status display
"""

from flask import Flask, render_template, jsonify, request
from genieacs_client import (
    GenieACSClient, 
    get_optimal_channel_24ghz, 
    get_optimal_channel_5ghz
)
from olt_client import OLTClient
from database import init_db, search_onu_by_sn, search_onu_by_name, get_onu_count
from datetime import datetime
import os
import json

app = Flask(__name__)

# Initialize clients
genie = GenieACSClient()
olt = OLTClient()  # SNMP Read-Only OLT client with caching

# In-memory log for operations (simple approach)
operation_logs = []

def add_log(message, level="info"):
    """Add entry to operation log"""
    operation_logs.append({
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "level": level,
        "message": message
    })
    # Keep only last 100 logs
    if len(operation_logs) > 100:
        operation_logs.pop(0)


@app.route('/')
def index():
    """Serve main web UI"""
    return render_template('index.html')


@app.route('/api/test-connection')
def test_connection():
    """Test GenieACS connection"""
    result = genie.test_connection()
    return jsonify(result)


@app.route('/api/search')
def search_device():
    """
    Search device by SN or PPPoE username
    Query params: q (search query), type (sn or pppoe)
    
    Search order (for speed):
    1. Database (instant) - pre-indexed ONU data
    2. GenieACS (fast) - ACS devices
    3. Live SNMP (slow) - fallback if not found
    """
    import time
    start_time = time.time()
    
    query = request.args.get('q', '').strip()
    search_type = request.args.get('type', 'sn')
    
    if not query:
        return jsonify({"success": False, "message": "Query is required", "devices": []})
    
    add_log(f"Searching device: {query} (type: {search_type})")
    
    # ==== STEP 1: Database search (INSTANT) ====
    db_result = None
    if search_type == 'pppoe':
        db_result = search_onu_by_name(query)
    else:
        db_result = search_onu_by_sn(query)
    
    if db_result:
        elapsed = (time.time() - start_time) * 1000
        add_log(f"⚡ Found in database in {elapsed:.0f}ms")
        db_result["search_time_ms"] = elapsed
    
    # ==== STEP 2: GenieACS search ====
    if search_type == 'pppoe':
        result = genie.search_by_pppoe(query)
    else:
        result = genie.search_device(query)
    
    if result.get("success") and result.get("devices"):
        elapsed = (time.time() - start_time) * 1000
        add_log(f"Found {len(result['devices'])} device(s) in ACS ({elapsed:.0f}ms)")
        # Attach pre-fetched OLT data from database if available
        if db_result:
            result["olt_data"] = db_result
            result["olt_data_source"] = "database"
        result["search_time_ms"] = elapsed
        return jsonify(result)
    
    # ==== STEP 3: If found in DB but not ACS, return OLT-only ====
    if db_result:
        elapsed = (time.time() - start_time) * 1000
        add_log(f"Found in database (OLT only): {db_result.get('olt_name')}")
        return jsonify({
            "success": True,
            "devices": [],
            "olt_only": True,
            "olt_data": db_result,
            "olt_data_source": "database",
            "search_time_ms": elapsed,
            "message": "Device found in OLT database but not in ACS"
        })
    
    # ==== STEP 4: Live SNMP fallback (slow) ====
    add_log(f"Not in DB/ACS, trying live SNMP search...")
    
    if olt.enabled:
        olt_result = olt.search_by_cid(query)
        if olt_result.get("success"):
            elapsed = (time.time() - start_time) * 1000
            add_log(f"Found via live SNMP: {olt_result.get('olt_name')} ({elapsed:.0f}ms)")
            return jsonify({
                "success": True,
                "devices": [],
                "olt_only": True,
                "olt_data": olt_result,
                "olt_data_source": "live_snmp",
                "search_time_ms": elapsed,
                "message": "Device found in OLT but not in ACS"
            })
    
    elapsed = (time.time() - start_time) * 1000
    add_log(f"No devices found for: {query} ({elapsed:.0f}ms)", "warning")
    result["search_time_ms"] = elapsed
    return jsonify(result)


@app.route('/api/search/suggestions')
def search_suggestions():
    """
    Get search suggestions for name-based searches.
    Returns up to 10 matching ONUs for autocomplete dropdown.
    """
    query = request.args.get('q', '').strip()
    
    if not query or len(query) < 3:
        return jsonify({"success": False, "suggestions": [], "message": "Query too short"})
    
    try:
        from database import search_onu_suggestions
        suggestions = search_onu_suggestions(query, limit=10)
        return jsonify({
            "success": True,
            "suggestions": suggestions,
            "count": len(suggestions)
        })
    except Exception as e:
        return jsonify({"success": False, "suggestions": [], "message": str(e)})


@app.route('/api/device/<path:device_id>')
def get_device(device_id):
    """
    Get device WiFi configuration (fast - returns cached data).
    Frontend handles background refresh via /api/refresh endpoint.
    """
    add_log(f"Getting WiFi config for: {device_id}")
    result = genie.get_wifi_params(device_id)
    
    # Optimization: Attach OLT data immediately if available in DB
    # This prevents "double loading" on frontend
    if result.get("success") and result.get("wifi_config"):
        sn = result["wifi_config"].get("serial_number")
        if sn and olt.enabled:
            # Check DB (Instant)
            try:
                from database import search_onu_by_sn
                sn_clean = sn.replace(":", "").replace("-", "").upper()
                db_result = search_onu_by_sn(sn_clean)
                if db_result:
                    # Inject into wifi_config so frontend displayDevice() uses it
                    result["wifi_config"]["olt_data"] = db_result
            except Exception as e:
                print(f"Error attaching OLT data: {e}")

    # Note: OLT data is fetched asynchronously by frontend via /api/olt/status/<sn>
    # Note: Fresh data can be requested via /api/refresh endpoint (non-blocking)
    return jsonify(result)


@app.route('/api/ssids/<path:device_id>')
def get_ssids(device_id):
    """
    Get ALL SSIDs and connected devices for a device.
    Returns complete list of SSIDs with clients per SSID.
    """
    add_log(f"Getting all SSIDs for: {device_id}")
    result = genie.get_all_ssids(device_id)
    return jsonify(result)


@app.route('/api/optimize/<path:device_id>', methods=['POST'])
def optimize_wifi(device_id):
    """
    Optimize WiFi channels for device
    Supports quick_mode for fire-and-forget (user will manually Summon)
    """
    add_log(f"Starting WiFi optimization for: {device_id}")
    
    # Get current WiFi config to determine target channels
    config_result = genie.get_wifi_params(device_id)
    if not config_result.get("success"):
        add_log(f"Failed to get config: {config_result.get('message')}", "error")
        return jsonify(config_result)
    
    wifi_config = config_result.get("wifi_config", {})
    
    # Get current channels
    current_24ghz = wifi_config.get("wifi_24ghz", {}).get("channel")
    current_5ghz = wifi_config.get("wifi_5ghz", {}).get("channel")
    
    # Calculate optimal channels (auto rotate)
    new_24ghz = get_optimal_channel_24ghz(current_24ghz)
    new_5ghz = get_optimal_channel_5ghz(current_5ghz) if current_5ghz else None
    
    # Check if request wants specific channels or quick mode
    data = request.get_json() or {}
    if data.get("channel_24ghz"):
        new_24ghz = int(data.get("channel_24ghz"))
    if data.get("channel_5ghz") and current_5ghz is not None:
        new_5ghz = int(data.get("channel_5ghz"))
    
    quick_mode = data.get("quick_mode", False)
    
    add_log(f"Target: 2.4GHz {current_24ghz} → {new_24ghz}" + 
            (f", 5GHz {current_5ghz} → {new_5ghz}" if current_5ghz else " (no 5GHz)"))
    
    if quick_mode:
        # Quick mode: just submit task and return immediately
        result = genie.set_wifi_channel(device_id, new_24ghz, new_5ghz)
        if result.get("success"):
            add_log("📤 Task submitted (quick mode). Click Summon in GenieACS to apply.", "success")
            result["optimization"] = {
                "previous": {"channel_24ghz": current_24ghz, "channel_5ghz": current_5ghz},
                "new": {"channel_24ghz": new_24ghz, "channel_5ghz": new_5ghz}
            }
            result["message"] = "Task submitted. Click Summon in GenieACS UI to apply changes."
        else:
            add_log(f"❌ {result.get('message')}", "error")
    else:
        # Normal mode: wait for verification
        result = genie.optimize_and_verify(device_id, new_24ghz, new_5ghz)
        
        if result.get("success"):
            add_log(f"✅ Optimization verified! Took {result.get('attempts', '?')} attempts", "success")
            result["optimization"] = {
                "previous": result.get("previous", {"channel_24ghz": current_24ghz, "channel_5ghz": current_5ghz}),
                "new": result.get("current", {"channel_24ghz": new_24ghz, "channel_5ghz": new_5ghz})
            }
        else:
            add_log(f"❌ {result.get('message')}", "error")
    
    return jsonify(result)


@app.route('/api/refresh/<path:device_id>', methods=['POST'])
def refresh_device(device_id):
    """Trigger device refresh to get latest values"""
    add_log(f"Refreshing device: {device_id}")
    result = genie.refresh_device(device_id)
    return jsonify(result)


@app.route('/api/logs')
def get_logs():
    """Get operation logs"""
    return jsonify({"logs": operation_logs[-50:]})  # Last 50 logs


@app.route('/api/devices/<path:device_id>')
def get_connected_devices(device_id):
    """Get list of connected devices (hosts)"""
    add_log(f"Getting connected devices for {device_id}")
    result = genie.get_connected_devices(device_id)
    return jsonify(result)


@app.route('/api/password/<path:device_id>', methods=['POST'])
def change_password(device_id):
    """Change WiFi password"""
    data = request.get_json() or {}
    password = data.get("password", "")
    band = data.get("band", "24ghz")
    
    if not password:
        return jsonify({"success": False, "message": "Password is required"})
    
    add_log(f"Changing WiFi password for {device_id} ({band})")
    result = genie.set_wifi_password(device_id, password, band)
    
    if result.get("success"):
        add_log(f"✅ Password change task submitted", "success")
    else:
        add_log(f"❌ {result.get('message')}", "error")
    
    return jsonify(result)


@app.route('/api/ssid/<path:device_id>', methods=['POST'])
def change_ssid(device_id):
    """Change WiFi SSID"""
    data = request.get_json() or {}
    ssid = data.get("ssid", "").strip()
    band = data.get("band", "24ghz")
    
    if not ssid:
        return jsonify({"success": False, "message": "SSID is required"})
    if len(ssid) > 32:
        return jsonify({"success": False, "message": "SSID max 32 characters"})
    
    add_log(f"Changing SSID to '{ssid}' for {device_id} ({band})")
    result = genie.set_wifi_ssid(device_id, ssid, band)
    
    if result.get("success"):
        add_log(f"✅ SSID change task submitted", "success")
    else:
        add_log(f"❌ {result.get('message')}", "error")
    
    return jsonify(result)


@app.route('/api/channels')
def get_channel_options():
    """Get available channel options"""
    return jsonify({
        "channels_24ghz": [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11],
        "recommended_24ghz": [1, 6, 11],
        "channels_5ghz": [36, 40, 44, 48, 52, 56, 60, 64, 100, 104, 108, 112, 116, 132, 136, 140, 149, 153, 157, 161, 165],
        "recommended_5ghz": [36, 40, 44, 48, 149, 153, 157, 161]
    })


@app.route('/api/olt/status/<serial_number>')
def get_olt_status(serial_number):
    """Get OLT status for a device by serial number (fast SNMP read-only)"""
    if not olt.enabled:
        return jsonify({"success": False, "message": "OLT not configured"})
    
    try:
        result = olt.get_onu_details(serial_number)
        return jsonify(result)
    except Exception as e:
        return jsonify({"success": False, "message": str(e)})


@app.route('/api/olt/status-stream/<serial_number>')
def get_olt_status_stream(serial_number):
    """Stream OLT search progress using Server-Sent Events"""
    if not olt.enabled:
        return jsonify({"success": False, "message": "OLT not configured"})
    
    def generate():
        import queue
        import threading
        
        progress_queue = queue.Queue()
        result_queue = queue.Queue()
        
        def progress_callback(progress_data):
            progress_queue.put(progress_data)
        
        def search_thread():
            try:
                result = olt.get_onu_details(serial_number, progress_callback)
                result_queue.put(result)
            except Exception as e:
                result_queue.put({"success": False, "message": str(e)})
        
        # Start search in background thread
        thread = threading.Thread(target=search_thread)
        thread.daemon = True
        thread.start()
        
        # Stream progress
        while thread.is_alive() or not progress_queue.empty():
            try:
                progress = progress_queue.get(timeout=0.1)
                yield f"data: {json.dumps({'type': 'progress', 'data': progress})}\n\n"
            except queue.Empty:
                continue
        
        # Send final result
        try:
            result = result_queue.get(timeout=0.5)
            yield f"data: {json.dumps({'type': 'result', 'data': result})}\n\n"
        except queue.Empty:
            yield f"data: {json.dumps({'type': 'result', 'data': {'success': False, 'message': 'Timeout'}})}\n\n"
    
    return app.response_class(generate(), mimetype='text/event-stream')



@app.route('/api/olt/cache-stats')
def get_olt_cache_stats():
    """Get OLT cache statistics"""
    return jsonify(olt.get_cache_stats())


@app.route('/api/olt/sync', methods=['POST'])
def trigger_olt_sync():
    """Manually trigger OLT cache sync"""
    if not olt.enabled:
        return jsonify({"success": False, "message": "OLT not configured"})
    
    add_log("Manual OLT sync triggered...")
    result = olt.force_sync()
    if result.get("success"):
        add_log(f"OLT sync complete: {result.get('count')} ONUs cached", "success")
    else:
        add_log(f"OLT sync failed: {result.get('message')}", "error")
    return jsonify(result)


@app.route('/api/reboot/<path:device_id>', methods=['POST'])
def reboot_device(device_id):
    """Reboot modem via TR-069"""
    add_log(f"🔄 Reboot request for: {device_id}")
    
    result = genie.reboot_device(device_id)
    
    if result.get("success"):
        add_log(f"✅ Reboot command sent to {device_id}", "success")
    else:
        add_log(f"❌ Reboot failed: {result.get('message')}", "error")
    
    return jsonify(result)


if __name__ == '__main__':
    print("=" * 50)
    print("  WiFi Optimizer Tool for ISP Helpdesk")
    print("=" * 50)
    print(f"  GenieACS URL: {os.getenv('GENIEACS_URL', 'http://103.217.209.100:7557')}")
    print("  Starting server on http://localhost:5000")
    print("=" * 50)
    
    # Initialize database
    print("  📦 Initializing database...")
    init_db()
    db_count = get_onu_count()
    print(f"     Database: {db_count} ONUs indexed")
    
    # Test connection on startup
    test = genie.test_connection()
    if test.get("success"):
        print("  ✅ GenieACS connection: OK")
    else:
        print(f"  ⚠️  GenieACS connection: {test.get('message')}")
    
    # Show OLT status and start background sync
    if olt.enabled:
        print(f"  ✅ OLT SNMP (read-only): {olt.get_olt_count()} OLT(s) configured")
        print(f"     OLTs: {', '.join(olt.get_olt_list())}")
        cache_stats = olt.get_cache_stats()
        print(f"     Cache: {cache_stats.get('count', 0)} ONUs cached")
        
        # Start background sync (every 5 minutes) - ONLY ON SERVER (Linux)
        # Prevent high CPU usage on local development machine (macOS)
        import platform
        if platform.system() == 'Linux':
            print("  🔄 Starting background sync thread (Linux detected)")
            olt.start_background_sync(interval_minutes=5)
        else:
            print("  🛑 Background sync DISABLED on local machine (save CPU)")
            print("     To sync locally, use: POST /api/olt/sync")
    else:
        print("  ⚠️  OLT SNMP: Not configured (optional)")
    
    print("=" * 50)
    
    app.run(debug=True, host='0.0.0.0', port=5001)
