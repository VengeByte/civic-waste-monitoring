// Configuration & State
    const API_BASE = (window.location.origin && window.location.origin.startsWith('http'))
      ? window.location.origin
      : 'http://127.0.0.1:8000';
    const API_ENDPOINT = `${API_BASE}/api/report`;
    const MAX_CLIENT_UPLOAD_BYTES = 10 * 1024 * 1024; // Matches backend MAX_UPLOAD_BYTES default
    const REPORT_REQUEST_TIMEOUT_MS = 45000;
    let selectedFile = null;
    let leafletMap = null;
    let marker = null;
    let currentResponseData = null;
    let gmailConfigured = false;
    let gmailConnected = false;
    let gmailEmail = null;
    let gmailAuthPending = false;

    // Initialize Map and Defaults on DOMContentLoaded
    document.addEventListener('DOMContentLoaded', () => {
      initMap();
      refreshTimestamp();
      refreshGmailStatus();
      checkUrlAuthStatus();
    });

    // 1. Leaflet Map Initialization
    function initMap() {
      const defaultLat = 30.7500;
      const defaultLon = 76.7700;

      leafletMap = L.map('map', {
        center: [defaultLat, defaultLon],
        zoom: 13,
        zoomControl: true,
      });

      // Official Free OpenStreetMap tile server (no API key required)
      L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
        maxZoom: 19,
        attribution: '&copy; <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener noreferrer">OpenStreetMap</a> contributors'
      }).addTo(leafletMap);

      // Custom marker icon
      const customIcon = L.icon({
        iconUrl: 'https://unpkg.com/leaflet@1.9.4/dist/images/marker-icon.png',
        iconRetinaUrl: 'https://unpkg.com/leaflet@1.9.4/dist/images/marker-icon-2x.png',
        shadowUrl: 'https://unpkg.com/leaflet@1.9.4/dist/images/marker-shadow.png',
        iconSize: [25, 41],
        iconAnchor: [12, 41],
        popupAnchor: [1, -34],
      });

      marker = L.marker([defaultLat, defaultLon], {
        draggable: true,
        icon: customIcon
      }).addTo(leafletMap);

      // Sync coordinates on marker drag in real-time
      marker.on('drag', function (e) {
        const position = marker.getLatLng();
        updateCoordinatesUI(position.lat, position.lng);
      });

      marker.on('dragend', function (e) {
        const position = marker.getLatLng();
        updateCoordinatesUI(position.lat, position.lng);
      });

      // Move marker and update inputs on map click
      leafletMap.on('click', function (e) {
        marker.setLatLng(e.latlng);
        updateCoordinatesUI(e.latlng.lat, e.latlng.lng);
      });

      updateCoordinatesUI(defaultLat, defaultLon);

      // Invalidate size to guarantee smooth tile rendering
      setTimeout(() => {
        if (leafletMap) leafletMap.invalidateSize();
      }, 300);
    }

    function updateCoordinatesUI(lat, lon) {
      const latEl = document.getElementById('lat-input');
      const lonEl = document.getElementById('lon-input');
      if (latEl) latEl.value = Number(lat).toFixed(6);
      if (lonEl) lonEl.value = Number(lon).toFixed(6);

      const addrDisplay = document.getElementById('map-address-display');
      if (addrDisplay) {
        addrDisplay.innerText = `Pin set at: ${Number(lat).toFixed(4)}, ${Number(lon).toFixed(4)}`;
      }
    }

    // Fallback to IP Geolocation via ipapi.co when GPS fails or times out
    async function fallbackToIpGeolocation() {
      try {
        const controller = new AbortController();
        const timeoutId = setTimeout(() => controller.abort(), 6000);

        const response = await fetch('https://ipapi.co/json/', {
          signal: controller.signal
        });
        clearTimeout(timeoutId);

        if (response.ok) {
          const data = await response.json();
          const ipLat = parseFloat(data.latitude);
          const ipLon = parseFloat(data.longitude);

          if (!isNaN(ipLat) && !isNaN(ipLon)) {
            if (marker && leafletMap) {
              marker.setLatLng([ipLat, ipLon]);
              leafletMap.setView([ipLat, ipLon], 13);
              updateCoordinatesUI(ipLat, ipLon);
              const addrDisplay = document.getElementById('map-address-display');
              if (addrDisplay && data.city) {
                addrDisplay.innerText = `${data.city}, ${data.region || ''} (${ipLat.toFixed(3)}, ${ipLon.toFixed(3)})`;
              }
            }
            return;
          }
        }
      } catch (ipErr) {
        console.warn("IP Geolocation fallback unfulfilled:", ipErr.message);
      }

      if (marker) {
        const currentPos = marker.getLatLng();
        updateCoordinatesUI(currentPos.lat, currentPos.lng);
      }
    }

    // Locate User GPS with ipapi.co fallback
    function locateUserGPS() {
      if (!navigator.geolocation) {
        fallbackToIpGeolocation();
        return;
      }

      navigator.geolocation.getCurrentPosition(
        (pos) => {
          const lat = pos.coords.latitude;
          const lon = pos.coords.longitude;
          if (marker && leafletMap) {
            marker.setLatLng([lat, lon]);
            leafletMap.setView([lat, lon], 15);
            updateCoordinatesUI(lat, lon);
            const addrDisplay = document.getElementById('map-address-display');
            if (addrDisplay) {
              addrDisplay.innerText = `Current location: ${lat.toFixed(4)}, ${lon.toFixed(4)}`;
            }
          }
        },
        (err) => {
          fallbackToIpGeolocation();
        },
        {
          enableHighAccuracy: false,
          timeout: 15000,
          maximumAge: 60000
        }
      );
    }

    // EXIF GPS Extraction Helper
    function parseExifCoordPart(coord) {
      if (typeof coord === 'number') return coord;
      if (coord && typeof coord === 'object') {
        if ('numerator' in coord && 'denominator' in coord) {
          return coord.denominator ? coord.numerator / coord.denominator : 0;
        }
        if (typeof coord.valueOf === 'function') {
          const val = coord.valueOf();
          if (typeof val === 'number') return val;
        }
      }
      return parseFloat(coord) || 0;
    }

    function convertDMSToDD(dms, ref) {
      if (!Array.isArray(dms) || dms.length < 3) return null;
      const deg = parseExifCoordPart(dms[0]);
      const min = parseExifCoordPart(dms[1]);
      const sec = parseExifCoordPart(dms[2]);
      let dd = deg + (min / 60) + (sec / 3600);
      const direction = String(ref || '').trim().toUpperCase();
      if (direction === 'S' || direction === 'W') {
        dd = -dd;
      }
      return dd;
    }

    function extractGpsFromImage(file) {
      if (typeof EXIF === 'undefined' || !file) return;

      try {
        EXIF.getData(file, function () {
          const latData = EXIF.getTag(this, "GPSLatitude");
          const latRef = EXIF.getTag(this, "GPSLatitudeRef") || "N";
          const lonData = EXIF.getTag(this, "GPSLongitude");
          const lonRef = EXIF.getTag(this, "GPSLongitudeRef") || "E";

          if (latData && lonData) {
            const lat = convertDMSToDD(latData, latRef);
            const lon = convertDMSToDD(lonData, lonRef);

            if (lat !== null && lon !== null && !isNaN(lat) && !isNaN(lon) && lat >= -90 && lat <= 90 && lon >= -180 && lon <= 180) {
              if (marker && leafletMap) {
                marker.setLatLng([lat, lon]);
                leafletMap.setView([lat, lon], 15);
                updateCoordinatesUI(lat, lon);
                const addrDisplay = document.getElementById('map-address-display');
                if (addrDisplay) {
                  addrDisplay.innerText = `Photo location: ${lat.toFixed(4)}, ${lon.toFixed(4)}`;
                }
              }
              const badge = document.getElementById('exif-gps-badge');
              if (badge) {
                badge.classList.remove('hidden');
              }
            }
          }
        });
      } catch (err) {
        console.warn("Could not inspect image EXIF GPS:", err);
      }
    }

    // Refresh Timestamp (Indian Standard Time - IST)
    function refreshTimestamp() {
      const now = new Date();
      const parts = new Intl.DateTimeFormat('en-GB', {
        timeZone: 'Asia/Kolkata',
        year: 'numeric',
        month: '2-digit',
        day: '2-digit',
        hour: '2-digit',
        minute: '2-digit',
        second: '2-digit',
        hour12: false
      }).formatToParts(now);
      const get = t => parts.find(p => p.type === t)?.value || '00';
      const tsEl = document.getElementById('timestamp-input');
      if (tsEl) {
        tsEl.value = `${get('year')}-${get('month')}-${get('day')} ${get('hour')}:${get('minute')}:${get('second')} IST`;
      }
    }

    // 2. File Drag and Drop Handlers
    function handleDragOver(e) {
      e.preventDefault();
      e.stopPropagation();
      document.getElementById('dropzone').classList.add('border-emerald-400', 'bg-slate-800/80');
    }

    function handleDragLeave(e) {
      e.preventDefault();
      e.stopPropagation();
      document.getElementById('dropzone').classList.remove('border-emerald-400', 'bg-slate-800/80');
    }

    function handleDrop(e) {
      e.preventDefault();
      e.stopPropagation();
      document.getElementById('dropzone').classList.remove('border-emerald-400', 'bg-slate-800/80');
      const files = e.dataTransfer.files;
      if (files && files.length > 0) {
        processSelectedFile(files[0]);
      }
    }

    function handleFileSelect(e) {
      const files = e.target.files;
      if (files && files.length > 0) {
        processSelectedFile(files[0]);
      }
    }

    function processSelectedFile(file) {
      if (!file.type.startsWith('image/')) {
        showError("Invalid File", "Please select a photo of the waste site (JPEG, PNG, WebP).");
        return;
      }
      if (file.size > MAX_CLIENT_UPLOAD_BYTES) {
        const mb = (MAX_CLIENT_UPLOAD_BYTES / (1024 * 1024)).toFixed(0);
        showError("Photo Too Large", `Please choose an image smaller than ${mb} MB.`);
        return;
      }

      selectedFile = file;
      document.getElementById('file-name').innerText = file.name + ' (' + (file.size / 1024).toFixed(1) + ' KB)';

      const reader = new FileReader();
      reader.onload = (e) => {
        document.getElementById('image-preview').src = e.target.result;
        document.getElementById('upload-prompt').classList.add('hidden');
        document.getElementById('image-preview-wrapper').classList.remove('hidden');
      };
      reader.readAsDataURL(file);

      // Attempt client-side EXIF GPS extraction
      extractGpsFromImage(file);
    }

    function clearSelectedFile(e) {
      if (e) e.stopPropagation();
      selectedFile = null;
      document.getElementById('file-input').value = '';
      document.getElementById('image-preview').src = '';
      document.getElementById('image-preview-wrapper').classList.add('hidden');
      document.getElementById('upload-prompt').classList.remove('hidden');
      const badge = document.getElementById('exif-gps-badge');
      if (badge) badge.classList.add('hidden');
    }

    // 3. Form Submission & API Request Pipeline
    async function handleFormSubmit(e) {
      e.preventDefault();
      dismissError();
      hideEmailStatus();

      if (!selectedFile) {
        showError("Photo Needed", "Please choose or drop a photo of the waste before submitting.");
        return;
      }

      const lat = document.getElementById('lat-input').value;
      const lon = document.getElementById('lon-input').value;
      const capturedAt = document.getElementById('timestamp-input').value;

      const formData = new FormData();
      formData.append('file', selectedFile);
      formData.append('lat', lat);
      formData.append('lon', lon);
      formData.append('captured_at', capturedAt);

      // UI Loading States
      setLoadingState(true);
      const controller = new AbortController();
      const timeoutId = setTimeout(() => controller.abort(), REPORT_REQUEST_TIMEOUT_MS);

      try {
        const response = await fetch(API_ENDPOINT, {
          method: 'POST',
          body: formData,
          signal: controller.signal,
        });
        clearTimeout(timeoutId);

        if (!response.ok) {
          const errData = await response.json().catch(() => ({}));
          const httpErr = new Error(errData.detail || `Server returned HTTP ${response.status}`);
          httpErr.isServerResponse = true;
          throw httpErr;
        }

        const data = await response.json();
        currentResponseData = data;
        renderResults(data);

      } catch (err) {
        clearTimeout(timeoutId);
        console.error("Submission failed:", err);
        if (err.name === 'AbortError') {
          showError(
            "Request Timed Out",
            `The server took longer than ${Math.round(REPORT_REQUEST_TIMEOUT_MS / 1000)}s to analyze the photo. Please try again.`
          );
        } else if (err.isServerResponse) {
          showError("Report Submission Failed", err.message);
        } else {
          showError(
            "Connection Problem",
            `Could not reach the server (${err.message}). Please check that the server is active.`
          );
        }
      } finally {
        setLoadingState(false);
      }
    }

    function setLoadingState(isLoading) {
      const submitBtn = document.getElementById('submit-btn');
      const progressContainer = document.getElementById('progress-container');
      const stepText = document.getElementById('progress-step-text');
      const progressBar = document.getElementById('progress-bar');
      const s1 = document.getElementById('substep-1');
      const s2 = document.getElementById('substep-2');
      const s3 = document.getElementById('substep-3');

      if (isLoading) {
        submitBtn.disabled = true;
        submitBtn.classList.add('opacity-60', 'cursor-not-allowed');
        document.getElementById('btn-icon').innerText = '⏳';
        document.getElementById('btn-text').innerText = 'Preparing Your Complaint...';
        progressContainer.classList.remove('hidden');

        stepText.innerText = 'Uploading photo, blurring PII, analyzing waste, and locating officer...';
        progressBar.classList.add('animate-pulse');
        progressBar.style.width = '100%';
        if (s1) s1.className = 'text-emerald-400 font-semibold';
        if (s2) s2.className = 'text-teal-400 font-semibold';
        if (s3) s3.className = 'text-cyan-400 font-semibold';
      } else {
        submitBtn.disabled = false;
        submitBtn.classList.remove('opacity-60', 'cursor-not-allowed');
        document.getElementById('btn-icon').innerText = '✨';
        document.getElementById('btn-text').innerText = 'Check Photo & Prepare Complaint';
        progressContainer.classList.add('hidden');
        progressBar.classList.remove('animate-pulse');
        progressBar.style.width = '100%';
      }
    }

    // 4. Render Response Results
    function renderResults(data) {
      document.getElementById('empty-state').classList.add('hidden');
      const negativeCard = document.getElementById('negative-result');
      const positiveCard = document.getElementById('positive-result');

      // Negative Case: Zero waste detected
      if (data.garbage_detected === false) {
        positiveCard.classList.add('hidden');
        positiveCard.classList.remove('fade-enter-active');
        negativeCard.classList.remove('hidden');
        requestAnimationFrame(() => {
          negativeCard.classList.add('fade-enter-active');
        });

        if (data.sanitized_image_b64) {
          document.getElementById('negative-preview-img').src = 'data:image/jpeg;base64,' + data.sanitized_image_b64;
        }

        const piiBadge = document.getElementById('negative-pii-badge');
        if (piiBadge) {
          if (data.pii_blurred) {
            piiBadge.className = 'inline-flex items-center gap-1.5 px-3 py-1 rounded-lg text-xs font-semibold bg-emerald-500/10 text-emerald-300 border border-emerald-500/30';
            piiBadge.innerText = '🛡️ Privacy Protected (Faces Blurred)';
          } else {
            piiBadge.className = 'inline-flex items-center gap-1.5 px-3 py-1 rounded-lg text-xs font-semibold bg-emerald-500/10 text-emerald-300 border border-emerald-500/30';
            piiBadge.innerText = '✓ Privacy Checked';
          }
        }

        negativeCard.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
        return;
      }

      // Positive Case: Waste confirmed & complaint compiled
      negativeCard.classList.add('hidden');
      negativeCard.classList.remove('fade-enter-active');
      positiveCard.classList.remove('hidden');
      requestAnimationFrame(() => {
        positiveCard.classList.add('fade-enter-active');
      });

      // 1. Sanitized image
      if (data.sanitized_image_b64) {
        document.getElementById('sanitized-img').src = 'data:image/jpeg;base64,' + data.sanitized_image_b64;
      }

      // 2. PII Status Badge
      const piiBadge = document.getElementById('pii-status-badge');
      if (piiBadge) {
        if (data.pii_blurred) {
          piiBadge.className = 'px-3 py-1 rounded-full text-xs font-semibold bg-emerald-500/15 text-emerald-300 border border-emerald-500/30 flex items-center gap-1.5';
          piiBadge.innerHTML = '🛡️ Privacy Protected (Faces & Plates Blurred)';
        } else {
          piiBadge.className = 'px-3 py-1 rounded-full text-xs font-semibold bg-emerald-500/15 text-emerald-300 border border-emerald-500/30 flex items-center gap-1.5';
          piiBadge.innerHTML = '✓ Privacy Checked (No Private Data)';
        }
      }

      // 3. Waste Severity Details
      const vlm = data.vlm_result || {};
      const severity = String(vlm.severity || 'medium').toLowerCase();
      const sevBadge = document.getElementById('severity-badge');

      if (sevBadge) {
        if (severity === 'high') {
          sevBadge.className = 'inline-block px-3 py-1 rounded-full text-xs font-bold uppercase tracking-wide bg-rose-500/20 text-rose-300 border border-rose-500/40';
          sevBadge.innerText = 'High Priority Waste';
        } else if (severity === 'medium') {
          sevBadge.className = 'inline-block px-3 py-1 rounded-full text-xs font-bold uppercase tracking-wide bg-amber-500/20 text-amber-300 border border-amber-500/40';
          sevBadge.innerText = 'Moderate Waste';
        } else {
          sevBadge.className = 'inline-block px-3 py-1 rounded-full text-xs font-bold uppercase tracking-wide bg-emerald-500/20 text-emerald-300 border border-emerald-500/40';
          sevBadge.innerText = 'Low Priority Waste';
        }
      }

      const confVal = document.getElementById('confidence-val');
      if (confVal) {
        confVal.innerText = (Number(vlm.confidence || 0.95) * 100).toFixed(0) + '%';
      }

      // Waste stream tags
      const wasteContainer = document.getElementById('waste-tags');
      wasteContainer.innerHTML = '';
      const rawTypes = vlm.waste_types || ['Household Waste'];
      const types = Array.isArray(rawTypes) ? rawTypes : [String(rawTypes)];
      types.forEach(t => {
        const span = document.createElement('span');
        span.className = 'px-2.5 py-1 rounded-lg bg-slate-800 text-slate-200 border border-slate-700 text-xs font-medium';
        span.innerText = t;
        wasteContainer.appendChild(span);
      });

      // 4. Authority Details
      const auth = data.authority || {};
      const matchType = auth.match_type || 'ward';
      const isWard = matchType === 'ward';
      const isCentral = matchType === 'central_fallback';

      document.getElementById('jurisdiction-name').innerText = auth.municipality_name || 'Municipal Corporation';
      document.getElementById('ward-name').innerText = isWard
        ? `Ward ${auth.ward_number || 'N/A'}: ${auth.ward_name || 'Local Area'}`
        : (auth.ward_name || auth.municipality_name || 'Municipal Corporation');
      document.getElementById('match-basis').innerText = isWard
        ? 'Matched by ward boundary'
        : isCentral
          ? 'Unmapped area — national grievance fallback'
          : `Matched via ${matchType.replace(/_/g, ' ')}`;
      const tierBadge = document.getElementById('routing-tier-badge');
      if (tierBadge) {
        const tierNum = auth.routing_tier || (isWard ? 1 : (isCentral ? 4 : 2));
        const conf = String(auth.confidence || 'medium').toLowerCase();
        tierBadge.innerText = `Tier ${tierNum} · ${conf.charAt(0).toUpperCase() + conf.slice(1)} confidence`;
        tierBadge.className = conf === 'high'
          ? 'px-2 py-0.5 rounded-full text-[10px] font-semibold border bg-emerald-500/10 text-emerald-300 border-emerald-500/30'
          : conf === 'low'
            ? 'px-2 py-0.5 rounded-full text-[10px] font-semibold border bg-amber-500/15 text-amber-300 border-amber-500/40'
            : 'px-2 py-0.5 rounded-full text-[10px] font-semibold border bg-sky-500/10 text-sky-300 border-sky-500/30';
      }
      const reviewWarn = document.getElementById('routing-review-warning');
      if (reviewWarn) {
        if (!auth.sanitary_inspector_email) {
          reviewWarn.innerText = 'No verified municipal email configured for this location. Please add a recipient in Gmail or submit via the linked portal.';
          reviewWarn.classList.remove('hidden');
        } else if (auth.needs_manual_review) {
          reviewWarn.innerText = 'Please verify the recipient email before sending — this boundary or region estimate is flagged for review.';
          reviewWarn.classList.remove('hidden');
        } else {
          reviewWarn.innerText = '';
          reviewWarn.classList.add('hidden');
        }
      }
      document.getElementById('officer-label').innerText = isWard ? 'Sanitary Officer:' : 'Office Email:';
      document.getElementById('officer-email').innerText = auth.sanitary_inspector_email || 'Not configured — enter in Gmail';

      const helpline = auth.helpline || '';
      document.getElementById('officer-helpline').innerText = helpline || 'Not available';
      document.getElementById('helpline-row').style.display = helpline ? 'flex' : 'none';

      const websiteLink = document.getElementById('municipal-website');
      if (auth.website && /^https?:\/\//i.test(auth.website)) {
        websiteLink.href = auth.website;
        websiteLink.classList.remove('hidden');
      } else {
        websiteLink.href = '#';
        websiteLink.classList.add('hidden');
      }

      const streetAddr = auth.formatted_address || auth.resolved_address || `${auth.latitude}, ${auth.longitude}`;
      document.getElementById('resolved-address-text').innerText = streetAddr;

      // 5. Complaint Draft Textarea
      const draft = data.draft || {};
      document.getElementById('complaint-textarea').value = draft.body || '';

      hideEmailStatus();

      // Smooth scroll into results
      positiveCard.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    }

    // 5. Gmail OAuth + draft creation
    function checkUrlAuthStatus() {
      const params = new URLSearchParams(window.location.search);
      const err = params.get('error');
      if (err) {
        if (err === 'oauth_denied' || err === 'access_denied') {
          showEmailStatus('Google sign-in was cancelled.', false);
        } else if (err === 'report_expired') {
          showEmailStatus('Session expired. Please click Submit again.', false);
        } else if (err === 'draft_failed') {
          showEmailStatus(`Could not create draft. ${params.get('detail') || 'Please try again.'}`, false);
        } else if (err === 'unconfigured') {
          showEmailStatus('Gmail integration is being configured by the administrator.', false);
        } else {
          showEmailStatus(`Notice: ${err}`, false);
        }
      }
    }

    async function refreshGmailStatus() {
      try {
        const response = await fetch(`${API_BASE}/auth/google/status`, { credentials: 'same-origin' });
        if (!response.ok) return;
        const status = await response.json();
        gmailConfigured = Boolean(status.configured);
        gmailConnected = Boolean(status.connected);
        gmailEmail = status.email || null;
        updateGmailNote();
      } catch (err) {
        console.warn('Could not read Gmail status:', err);
      }
    }

    function updateGmailNote() {
      const note = document.getElementById('gmail-account-note');
      if (!note) return;
      if (!gmailConfigured) {
        note.innerText = 'Gmail setup is pending. Administrator must set Google OAuth credentials.';
      } else {
        note.innerText = 'Gmail opens with your complaint and photo already attached. Just review and hit Send!';
      }
    }

    async function sendViaGmail() {
      if (!currentResponseData || !currentResponseData.report_id || !currentResponseData.draft) {
        showEmailStatus('No complaint ready. Please submit your photo first.', false);
        return;
      }
      if (!gmailConfigured) {
        showEmailStatus('Gmail is not configured on this server yet.', false);
        await refreshGmailStatus();
        return;
      }

      // 1. Immediately open a new tab on the user's click gesture (prevents popup blocker)
      const newTab = window.open('about:blank', '_blank');

      const btn = document.getElementById('btn-gmail');
      btn.disabled = true;
      showEmailStatus('Opening Gmail in a new tab...', true, true);

      // 2. Save any edits from the textarea before navigating
      const textareaVal = document.getElementById('complaint-textarea').value;
      try {
        await fetch(`${API_BASE}/api/reports/${encodeURIComponent(currentResponseData.report_id)}/draft`, {
          method: 'PATCH',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ body: textareaVal })
        });
      } catch (err) {
        console.warn('Failed to sync draft body before redirect:', err);
      }

      // 3. Navigate the new tab to Google OAuth & Gmail
      const targetUrl = `${API_BASE}/auth/google/start?report_id=${encodeURIComponent(currentResponseData.report_id)}`;
      if (newTab) {
        newTab.location.href = targetUrl;
      } else {
        // Fallback if popup was blocked
        window.location.href = targetUrl;
      }

      setTimeout(() => {
        btn.disabled = false;
        showEmailStatus('Opened Gmail in a new tab! Review your draft and press Send there.', true);
      }, 1200);
    }

    function showEmailStatus(message, ok, pending = false) {
      const el = document.getElementById('email-status');
      el.textContent = message;
      el.className = pending
        ? 'mt-2 p-2.5 rounded-xl text-xs border bg-slate-800/80 text-slate-300 border-slate-600'
        : ok
          ? 'mt-2 p-2.5 rounded-xl text-xs border bg-emerald-500/10 text-emerald-300 border-emerald-500/30'
          : 'mt-2 p-2.5 rounded-xl text-xs border bg-rose-500/10 text-rose-300 border-rose-500/30';
    }

    function hideEmailStatus() {
      const el = document.getElementById('email-status');
      if (!el) return;
      el.textContent = '';
      el.className = 'hidden mt-2 p-2.5 rounded-xl text-xs border';
    }

    // Copy Complaint to Clipboard
    function copyComplaintText() {
      const textarea = document.getElementById('complaint-textarea');
      textarea.select();
      navigator.clipboard.writeText(textarea.value).then(() => {
        const tooltip = document.getElementById('copy-tooltip');
        tooltip.classList.remove('hidden');
        document.getElementById('copy-btn-text').innerText = 'Copied!';
        setTimeout(() => {
          tooltip.classList.add('hidden');
          document.getElementById('copy-btn-text').innerText = 'Copy Text';
        }, 2000);
      }).catch(err => {
        console.error("Copy failed", err);
      });
    }

    // Error Banner Helpers
    function showError(title, msg) {
      document.getElementById('error-title').innerText = title;
      document.getElementById('error-message').innerText = msg;
      document.getElementById('error-banner').classList.remove('hidden');
      window.scrollTo({ top: 0, behavior: 'smooth' });
    }

    function dismissError() {
      document.getElementById('error-banner').classList.add('hidden');
    }
