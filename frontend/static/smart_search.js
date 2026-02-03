// Smart Search Override
async function searchDevice() {
    const q = document.getElementById("searchInput").value.trim();
    if (!q) { showToast("Masukkan kata kunci", "error"); return; }
    showLoading("Mencari...");
    try {
        const res = await fetch("/api/smart-search?q=" + encodeURIComponent(q));
        const data = await res.json();
        hideLoading();
        if (data.success && data.count > 0) {
            if (data.count === 1) {
                const r = data.results[0];
                if (r.serial_number) {
                    const acsRes = await fetch("/api/search?q=" + r.serial_number + "&type=sn");
                    const acsData = await acsRes.json();
                    if (acsData.devices && acsData.devices.length > 0) {
                        currentDeviceId = acsData.devices[0]._id;
                        await getDeviceConfig(currentDeviceId);
                    } else { displayOLTOnlyDevice(r); }
                }
                showToast("Device found!", "success");
            } else { showSelectionModal(data.results); }
        } else { showToast("Tidak ditemukan", "error"); }
    } catch (e) { hideLoading(); showToast(e.message, "error"); }
}

function showSelectionModal(results) {
    let modal = document.getElementById("selectionModal");
    if (!modal) {
        modal = document.createElement("div");
        modal.id = "selectionModal";
        modal.className = "modal-backdrop hidden";
        modal.innerHTML = '<div class="modal-content" style="max-width:600px"><div class="modal-header"><h3 id="selectionTitle">Pilih</h3><button class="close-btn" onclick="document.getElementById(\'selectionModal\').classList.add(\'hidden\')">&times;</button></div><div class="modal-body" id="selectionList" style="max-height:400px;overflow-y:auto"></div></div>';
        document.body.appendChild(modal);
    }
    modal.classList.remove("hidden");
    document.getElementById("selectionTitle").textContent = "Ditemukan " + results.length + " Hasil";
    const list = document.getElementById("selectionList");
    list.innerHTML = results.map((r, i) => '<div onclick="selectResult(' + i + ')" style="padding:12px;border:1px solid #eee;border-radius:8px;margin-bottom:8px;cursor:pointer;transition:all 0.2s" onmouseover="this.style.background=\'#f5f0ff\';this.style.borderColor=\'#9333ea\'" onmouseout="this.style.background=\'\';this.style.borderColor=\'#eee\'"><b>' + (r.onu_name || r.serial_number || "Unknown") + '</b><br><small style="color:#666">CID: ' + (r.cid || "-") + ' | SN: ' + (r.serial_number || "-") + '</small></div>').join("");
    window._searchResults = results;
}

async function selectResult(i) {
    document.getElementById("selectionModal").classList.add("hidden");
    const r = window._searchResults[i];
    if (r.serial_number) {
        showLoading("Loading...");
        const res = await fetch("/api/search?q=" + r.serial_number + "&type=sn");
        const data = await res.json();
        if (data.devices && data.devices.length > 0) {
            currentDeviceId = data.devices[0]._id;
            await getDeviceConfig(currentDeviceId);
        } else { displayOLTOnlyDevice(r); }
        hideLoading();
        showToast("Device loaded", "success");
    }
}

// Rebind events to use new searchDevice
document.getElementById("searchBtn").onclick = searchDevice;
document.getElementById("searchInput").onkeypress = function(e) { if (e.key === "Enter") searchDevice(); };
console.log("Smart Search loaded and bound.");
