/* Existing backend contracts are intentionally preserved.
 * POST /api/report: multipart {file,lat,lon,captured_at}
 * GET /auth/google/status
 * PATCH /api/reports/:report_id/draft: JSON {body}
 * GET /auth/google/start?report_id=...
 */
'use strict';

const API_BASE = window.location.protocol === 'http:' || window.location.protocol === 'https:'
  ? window.location.origin : 'http://127.0.0.1:8000';
const API_ENDPOINT = `${API_BASE}/api/report`;
const MAX_CLIENT_UPLOAD_BYTES = 10 * 1024 * 1024;
const REPORT_REQUEST_TIMEOUT_MS = 45000;
const INITIAL_LOCATION = [30.75, 76.77];
const $ = id => document.getElementById(id);
const state = {
  selectedFile: null, previewUrl: null, map: null, marker: null,
  locationSource: null, locationRevision: 0, currentResponse: null, loading: false,
  analysisController: null, cancelled: false, gpsRequest: 0, fileRequest: 0,
  gmailConfigured: null, gmailConnected: false, gmailEmail: null, gmailPending: false,
  gmailStatusRequest: 0, toastTimer: null
};

document.addEventListener('DOMContentLoaded', () => {
  initTheme();
  // Privacy page shares the theme system, but not the report form.
  if (!$('report-form')) return;
  initMap();
  refreshTimestamp();
  updateProgress();
  refreshGmailStatus();
  checkUrlAuthStatus();
  $('photo-dialog').addEventListener('click', event => {
    if (event.target === $('photo-dialog')) closePhoto();
  });
  $('reset-btn').addEventListener('click', resetReport);
  window.addEventListener('pagehide', event => {
    if (!event.persisted && state.previewUrl) URL.revokeObjectURL(state.previewUrl);
  });
});

function initTheme() {
  let saved;
  try { saved = localStorage.getItem('civic-theme'); } catch (_) {}
  const preferred = window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
  applyTheme(saved === 'dark' || saved === 'light' ? saved : preferred);
  $('theme-toggle')?.addEventListener('click', () => {
    const theme = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
    applyTheme(theme);
    try { localStorage.setItem('civic-theme', theme); } catch (_) {}
  });
}
function applyTheme(theme) {
  document.documentElement.dataset.theme = theme;
  const isDark = theme === 'dark';
  const icon = $('theme-icon');
  const button = $('theme-toggle');
  if (icon) icon.textContent = isDark ? '☀' : '☾';
  if (button) {
    button.setAttribute('aria-label', isDark ? 'Switch to light theme' : 'Switch to dark theme');
    button.title = isDark ? 'Switch to light theme' : 'Switch to dark theme';
  }
  document.querySelector('meta[name="theme-color"]')?.setAttribute('content', isDark ? '#10201a' : '#f4f6f2');
}

// Map controls with automatic pin tracking and a manual-coordinate fallback.
function initMap() {
  $('manual-lat').value = INITIAL_LOCATION[0];
  $('manual-lon').value = INITIAL_LOCATION[1];
  if (typeof L === 'undefined') {
    $('map-fallback').classList.remove('hidden');
    $('coordinate-details').open = true;
    return;
  }
  try {
    state.map = L.map('map', { center: INITIAL_LOCATION, zoom: 13, scrollWheelZoom: true });
    const tileLayer = L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
      maxZoom: 19,
      attribution: '&copy; <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener noreferrer">OpenStreetMap</a> contributors'
    });
    tileLayer.on('tileerror', () => {
      $('location-hint').textContent = 'Some map tiles could not load. You can still enter coordinates manually.';
      $('coordinate-details').open = true;
    });
    tileLayer.addTo(state.map);
    const markerIcon = L.divIcon({
      className: 'civic-map-marker',
      html: '<div class="map-marker-dot"></div>',
      iconSize: [29, 29], iconAnchor: [14, 29]
    });
    state.marker = L.marker(INITIAL_LOCATION, {
      draggable: true, icon: markerIcon, title: 'Move to the waste location', alt: 'Incident location pin'
    }).addTo(state.map);
    state.marker.on('drag', () => {
      if (state.loading || state.gmailPending) return;
      const position = state.marker.getLatLng();
      $('lat-input').value = position.lat.toFixed(6);
      $('lon-input').value = position.lng.toFixed(6);
      $('manual-lat').value = position.lat.toFixed(6);
      $('manual-lon').value = position.lng.toFixed(6);
      $('map-address-display').textContent = `Map pin: ${position.lat.toFixed(5)}, ${position.lng.toFixed(5)}`;
    });
    state.marker.on('dragend', () => {
      if (state.loading || state.gmailPending) return;
      const position = state.marker.getLatLng();
      setLocation(position.lat, position.lng, 'Map pin', false);
    });
    state.map.on('click', event => {
      if (!state.loading && !state.gmailPending) setLocation(event.latlng.lat, event.latlng.lng, 'Map pin', false);
    });
    state.map.on('zoomend moveend', () => state.map.invalidateSize({ pan: false }));
    setTimeout(() => state.map?.invalidateSize(), 150);
  } catch (error) {
    console.warn('Map unavailable:', error);
    state.map = null; state.marker = null;
    $('map-fallback').classList.remove('hidden');
    $('coordinate-details').open = true;
  }
}
function validCoordinates(lat, lon) {
  return Number.isFinite(lat) && Number.isFinite(lon) && lat >= -90 && lat <= 90 && lon >= -180 && lon <= 180;
}
function hasValidLocation() {
  const lat = Number($('lat-input').value), lon = Number($('lon-input').value);
  return $('lat-input').value.trim() !== '' && $('lon-input').value.trim() !== '' && validCoordinates(lat, lon);
}
function setLocation(lat, lon, source, zoom = false) {
  if (!validCoordinates(lat, lon) || state.loading || state.gmailPending) return;
  state.locationRevision++;
  state.gpsRequest++;
  state.locationSource = source;
  $('lat-input').value = lat.toFixed(6);
  $('lon-input').value = lon.toFixed(6);
  $('manual-lat').value = lat.toFixed(6);
  $('manual-lon').value = lon.toFixed(6);
  if (state.marker) {
    state.marker.setLatLng([lat, lon]);
    if (zoom) state.map.setView([lat, lon], 15);
  }
  $('map-address-display').textContent = `${source}: ${lat.toFixed(5)}, ${lon.toFixed(5)}`;
  $('location-hint').textContent = 'Using this pin position. Drag the pin or tap the map anytime to adjust.';
  $('exif-gps-badge').classList.toggle('hidden', source !== 'Photo GPS');
  $('locate-btn').disabled = false;
  $('locate-btn').innerHTML = '<span aria-hidden="true">⌖</span> Use my location';
  invalidateResult();
  updateProgress();
}
function applyManualCoordinates() {
  const latRaw = $('manual-lat').value.trim(), lonRaw = $('manual-lon').value.trim();
  const lat = Number(latRaw), lon = Number(lonRaw);
  if (!latRaw || !lonRaw || !validCoordinates(lat, lon)) {
    showError('Check the coordinates', 'Enter a latitude between -90 and 90, and a longitude between -180 and 180.');
    return;
  }
  setLocation(lat, lon, 'Manual coordinates', true);
  dismissError();
  showToast('Incident coordinates updated.');
}
function locateUserGPS() {
  if (state.loading || state.gmailPending || $('locate-btn').disabled) return;
  if (!navigator.geolocation) {
    showError('Location unavailable', 'This browser does not support GPS. Tap the map or enter coordinates manually.');
    return;
  }
  const request = ++state.gpsRequest;
  $('locate-btn').disabled = true;
  $('locate-btn').textContent = 'Finding location…';
  navigator.geolocation.getCurrentPosition(
    position => {
      if (request !== state.gpsRequest || state.loading || state.gmailPending) return;
      setLocation(position.coords.latitude, position.coords.longitude, 'Device location', true);
      const accuracy = position.coords.accuracy;
      if (Number.isFinite(accuracy)) $('location-hint').textContent = `Estimated accuracy: ±${Math.round(accuracy)} m. Check and adjust the pin if needed.`;
      dismissError();
      showToast('Device location selected.');
    },
    error => {
      if (request !== state.gpsRequest) return;
      $('locate-btn').disabled = state.loading;
      $('locate-btn').innerHTML = '<span aria-hidden="true">⌖</span> Use my location';
      const denied = error.code === 1;
      showError(denied ? 'Location permission not granted' : 'Could not find your location',
        'Tap the map or enter coordinates manually to mark the waste location. You can also retry device location.');
    }, { enableHighAccuracy: true, timeout: 15000, maximumAge: 60000 }
  );
}
function parseExifCoordPart(coord) {
  if (typeof coord === 'number') return coord;
  if (coord && typeof coord === 'object') {
    if ('numerator' in coord && 'denominator' in coord) return coord.denominator ? coord.numerator / coord.denominator : NaN;
    const val = coord.valueOf?.();
    if (typeof val === 'number') return val;
  }
  return Number(coord);
}
function convertDMSToDD(dms, ref) {
  if (!Array.isArray(dms) || dms.length < 3) return null;
  const [deg, min, sec] = dms.map(parseExifCoordPart);
  if (![deg, min, sec].every(Number.isFinite)) return null;
  const sign = ['S', 'W'].includes(String(ref || '').trim().toUpperCase()) ? -1 : 1;
  return sign * (deg + min/60 + sec/3600);
}
function extractGpsFromImage(file, request) {
  if (typeof EXIF === 'undefined' || !file) return;
  const revision = state.locationRevision;
  try {
    EXIF.getData(file, function () {
      if (request !== state.fileRequest || revision !== state.locationRevision || state.loading || (state.locationSource && state.locationSource !== 'Photo GPS')) return;
      const lat = convertDMSToDD(EXIF.getTag(this, 'GPSLatitude'), EXIF.getTag(this, 'GPSLatitudeRef'));
      const lon = convertDMSToDD(EXIF.getTag(this, 'GPSLongitude'), EXIF.getTag(this, 'GPSLongitudeRef'));
      if (lat !== null && lon !== null && validCoordinates(lat, lon)) {
        setLocation(lat, lon, 'Photo GPS', true);
        if (!state.map) $('coordinate-details').open = true;
        showToast('Pin moved to photo GPS. Adjust if needed.');
      }
    });
  } catch (error) { console.warn('Could not inspect photo GPS:', error); }
}
function refreshTimestamp() {
  const parts = new Intl.DateTimeFormat('en-GB', {
    timeZone: 'Asia/Kolkata', year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23'
  }).formatToParts(new Date());
  const get = type => parts.find(part => part.type === type)?.value || '00';
  $('timestamp-input').value = `${get('year')}-${get('month')}-${get('day')} ${get('hour')}:${get('minute')}:${get('second')} IST`;
}

// Photo upload, preview, drop, reset.
function openPhotoPicker(event) {
  if (!state.loading && !state.gmailPending && !$("upload-prompt").classList.contains("hidden") && !event.target.closest("button")) $("file-input").click();
}
function handleDragOver(event) {
  event.preventDefault(); event.stopPropagation();
  if (!state.loading) $('dropzone').classList.add('dragging');
}
function handleDragLeave(event) {
  event.preventDefault(); event.stopPropagation();
  if (!$('dropzone').contains(event.relatedTarget)) $('dropzone').classList.remove('dragging');
}
function handleDrop(event) {
  event.preventDefault(); event.stopPropagation();
  $('dropzone').classList.remove('dragging');
  if (!state.loading && event.dataTransfer?.files?.length) {
    processSelectedFile(event.dataTransfer.files[0]);
  }
}
function handleFileSelect(event) {
  if (!state.loading && event.target.files?.length) processSelectedFile(event.target.files[0]);
  event.target.value = ''; // Allows the same file to be picked again.
}
function processSelectedFile(file) {
  if (!file.type.startsWith('image/')) {
    showError('Choose an image', 'Select a photo such as JPEG, PNG or WebP.'); return;
  }
  if (file.size <= 0 || file.size > MAX_CLIENT_UPLOAD_BYTES) {
    showError('Photo size not supported', 'Choose a non-empty image of up to 10 MB.'); return;
  }
  const request = ++state.fileRequest;
  const url = URL.createObjectURL(file);
  const test = new Image();
  test.onload = () => {
    if (request !== state.fileRequest || state.loading) { URL.revokeObjectURL(url); return; }
    if (state.previewUrl) URL.revokeObjectURL(state.previewUrl);
    state.selectedFile = file; state.previewUrl = url;
    $('image-preview').src = url;
    $('file-name').textContent = `${file.name} · ${file.size >= 1048576 ? (file.size / 1048576).toFixed(1) + ' MB' : Math.max(1, Math.round(file.size / 1024)) + ' KB'}`;
    $('upload-prompt').classList.add('hidden');
    $('image-preview-wrapper').classList.remove('hidden');
    if (state.locationSource === 'Photo GPS') resetLocation();
    dismissError();
    invalidateResult();
    updateProgress();
    extractGpsFromImage(file, request);
  };
  test.onerror = () => {
    URL.revokeObjectURL(url);
    if (request === state.fileRequest) showError('Photo cannot be opened', 'Try exporting the photo as JPEG, PNG or WebP and uploading it again.');
  };
  test.src = url;
}
function clearSelectedFile(event) {
  event?.stopPropagation();
  if (state.loading) return;
  state.fileRequest++;
  state.selectedFile = null;
  if (state.previewUrl) URL.revokeObjectURL(state.previewUrl);
  state.previewUrl = null;
  $('file-input').value = '';
  $('image-preview').removeAttribute('src');
  $('image-preview-wrapper').classList.add('hidden');
  $('upload-prompt').classList.remove('hidden');
  if (state.locationSource === 'Photo GPS') resetLocation();
  invalidateResult();
  updateProgress();
}
function resetLocation() {
  state.locationRevision++; state.gpsRequest++;
  state.locationSource = null;
  $('lat-input').value = INITIAL_LOCATION[0].toFixed(6);
  $('lon-input').value = INITIAL_LOCATION[1].toFixed(6);
  $('manual-lat').value = INITIAL_LOCATION[0];
  $('manual-lon').value = INITIAL_LOCATION[1];
  $('exif-gps-badge').classList.add('hidden');
  $('map-address-display').textContent = `Pin location: ${INITIAL_LOCATION[0].toFixed(5)}, ${INITIAL_LOCATION[1].toFixed(5)} (Chandigarh)`;
  $('location-hint').textContent = 'Drag the pin, tap the map, or use your location to mark the exact waste spot.';
  $('locate-btn').disabled = false;
  $('locate-btn').innerHTML = '<span aria-hidden="true">⌖</span> Use my location';
  if (state.map && state.marker) { state.marker.setLatLng(INITIAL_LOCATION); state.map.setView(INITIAL_LOCATION, 13); }
}
function resetReport() {
  if (state.loading || state.gmailPending) return;
  if ((state.selectedFile || state.currentResponse || state.locationSource) && !window.confirm('Clear this report, including the current photo, location and draft?')) return;
  clearSelectedFile(); resetLocation();
  dismissError(); hideGlobalNotice(); invalidateResult(); updateProgress();
  $('report-form').scrollIntoView({ behavior: 'smooth', block: 'start' });
  showToast('Report reset.');
}
function chooseAnotherPhoto() {
  clearSelectedFile();
  $('report-form').scrollIntoView({ behavior: 'smooth', block: 'start' });
  $('file-input').click();
}
function viewPhoto(id, title) {
  const src = $(id)?.getAttribute('src');
  if (!src) return;
  $('dialog-title').textContent = title;
  $('dialog-image').src = src;
  if (typeof $('photo-dialog').showModal === 'function') $('photo-dialog').showModal();
  else window.open(src, '_blank', 'noopener,noreferrer');
}
function closePhoto() {
  if ($('photo-dialog').open) $('photo-dialog').close();
  $('dialog-image').removeAttribute('src');
}

// State and progress indicators reflect real client actions, not fake completion percentages.
function invalidateResult() {
  if (!state.currentResponse) {
    $('how-it-works')?.classList.remove('hidden');
    return;
  }
  state.currentResponse = null;
  $('empty-state').classList.remove('hidden');
  $('how-it-works')?.classList.remove('hidden');
  $('positive-result').classList.add('hidden'); $('negative-result').classList.add('hidden');
  $('sanitized-img').removeAttribute('src'); $('negative-preview-img').removeAttribute('src');
  $('complaint-textarea').value = ''; updateDraftCount(); hideEmailStatus();
}
function updateProgress() {
  const photo = !!state.selectedFile, location = hasValidLocation(), ready = photo && location;
  const result = !!state.currentResponse;
  const progress = Number(photo) + Number(location);
  $('form-state').textContent = `${progress} of 2 ready`;
  $('form-state').className = 'pill ' + (ready ? 'success' : 'neutral');
  $('photo-status').textContent = photo ? 'Added' : 'Required';
  $('photo-status').className = 'pill ' + (photo ? 'success' : 'neutral');
  $('location-status').textContent = location ? (state.locationSource ? 'Selected' : 'Pin ready') : 'Required';
  $('location-status').className = 'pill ' + (location ? 'success' : 'neutral');
  const current = !photo ? 'photo' : !location ? 'location' : 'review';
  for (const [key, completed, ordinal] of [['photo', photo, 1], ['location', location, 2], ['review', result, 3]]) {
    const stage = $('stage-' + key);
    stage.classList.toggle('complete', completed);
    stage.classList.toggle('current', !completed && current === key);
    stage.querySelector('.step-number').textContent = completed ? '✓' : ordinal;
    if (!completed && current === key) stage.setAttribute('aria-current', 'step');
    else stage.removeAttribute('aria-current');
  }
  for (const [id, done, message] of [
    ['photo', photo, photo ? 'Incident photo selected' : 'Waiting for incident photo'],
    ['location', location, state.locationSource ? `Using ${state.locationSource.toLowerCase()} coordinates` : location ? 'Using current map pin (adjust if needed)' : 'Enter valid coordinates'],
    ['review', result, result ? 'Analysis complete' : 'Available after analysis']
  ]) {
    $('check-' + id).classList.toggle('done', done);
    $('check-' + id).textContent = done ? '✓' : '○';
    $('check-' + id + '-text').textContent = message;
  }
  $('preview-status').textContent = state.loading ? 'Analyzing' : ready ? 'Ready to analyze' : 'Not ready';
  $('preview-status').className = 'pill ' + (ready ? 'success' : 'neutral');
  $('preview-heading').textContent = state.loading ? 'Checking your report…' : ready ? 'Everything is ready.' : 'Ready when you are.';
  $('preview-description').textContent = state.loading
    ? 'The server is analyzing your evidence and finding the reporting authority.'
    : ready ? 'Select Analyze photo & prepare report to continue. You can review the results before creating a draft.'
    : 'Add evidence and place the pin where the waste is. We’ll check the photo, identify the reporting authority, and prepare a draft for you.';
  $('submit-hint').textContent = ready ? 'The current map pin location will be submitted with your report.'
    : !photo ? 'Add an incident photo to continue.' : 'Enter valid coordinates to continue.';
  $('submit-btn').setAttribute('aria-busy', String(state.loading));
}

// Analysis request and existing multipart field names.
async function handleFormSubmit(event) {
  event.preventDefault();
  if (state.loading || state.gmailPending) return;
  dismissError(); hideEmailStatus();
  if (!state.selectedFile) { showError('Photo needed', 'Choose or drop a photo of the waste before continuing.'); $('choose-photo').focus(); return; }
  if (state.marker) {
    const pos = state.marker.getLatLng();
    if (validCoordinates(pos.lat, pos.lng)) {
      $('lat-input').value = pos.lat.toFixed(6);
      $('lon-input').value = pos.lng.toFixed(6);
    }
  }
  if (!hasValidLocation()) { showError('Check the waste location', 'Move the map pin, use your device location, or enter valid coordinates manually.'); $('locate-btn').focus(); return; }
  refreshTimestamp();
  const form = new FormData();
  form.append('file', state.selectedFile);
  form.append('lat', $('lat-input').value);
  form.append('lon', $('lon-input').value);
  form.append('captured_at', $('timestamp-input').value);
  invalidateResult();
  const controller = new AbortController();
  state.analysisController = controller;
  state.cancelled = false;
  const timeoutId = setTimeout(() => controller.abort(), REPORT_REQUEST_TIMEOUT_MS);
  setLoadingState(true);
  try {
    const response = await fetch(API_ENDPOINT, { method: 'POST', body: form, signal: controller.signal });
    const data = await response.json().catch(error => {
      if (error.name === 'AbortError') throw error;
      return null;
    });
    if (!response.ok) {
      const detail = typeof data?.detail === 'string' ? data.detail : `Server returned HTTP ${response.status}`;
      const error = new Error(detail); error.isServerResponse = true; throw error;
    }
    if (!data || typeof data.garbage_detected !== 'boolean') {
      const error = new Error('The server did not return a valid analysis. Please try again.'); error.isServerResponse = true; throw error;
    }
    state.currentResponse = data;
    renderResults(data);
  } catch (error) {
    if (error.name === 'AbortError') {
      if (state.cancelled) showToast('Analysis cancelled.');
      else showError('Request timed out', 'The server took longer than 45 seconds to analyze the photo. Please retry.');
    } else if (error.isServerResponse) showError('Analysis failed', error.message);
    else showError('Could not connect', 'Check your internet connection and that the backend server is running, then retry.');
    console.warn('Report request:', error);
  } finally {
    clearTimeout(timeoutId);
    state.analysisController = null;
    setLoadingState(false);
  }
}
function setLoadingState(isLoading) {
  state.loading = isLoading;
  $('report-fields').disabled = isLoading;
  $('reset-btn').disabled = isLoading;
  $('submit-btn').disabled = isLoading;
  $('btn-text').textContent = isLoading ? 'Analyzing your report…' : 'Analyze photo & prepare report';
  $('btn-icon').textContent = isLoading ? '…' : '→';
  $('progress-container').classList.toggle('hidden', !isLoading);
  if (isLoading) {
    state.gpsRequest++;
    state.marker?.dragging?.disable();
  } else {
    const hasPositiveReport = state.currentResponse?.garbage_detected === true;
    $('how-it-works')?.classList.toggle('hidden', hasPositiveReport);
    state.marker?.dragging?.enable();
    $('locate-btn').disabled = false;
    $('locate-btn').innerHTML = '<span aria-hidden="true">⌖</span> Use my location';
  }
  updateProgress();
}
function cancelAnalysis() {
  if (!state.analysisController) return;
  state.cancelled = true;
  state.analysisController.abort();
}
function renderResults(data) {
  $('empty-state').classList.add('hidden');
  const negative = data.garbage_detected === false;
  $('how-it-works')?.classList.toggle('hidden', !negative);
  $('positive-result').classList.toggle('hidden', negative);
  $('negative-result').classList.toggle('hidden', !negative);
  const image = $(negative ? 'negative-preview-img' : 'sanitized-img');
  image.removeAttribute('src');
  if (typeof data.sanitized_image_b64 === 'string' && data.sanitized_image_b64) {
    image.src = 'data:image/jpeg;base64,' + data.sanitized_image_b64;
  }
  const pii = $(negative ? 'negative-pii-badge' : 'pii-status-badge');
  pii.className = 'pill success';
  pii.textContent = data.pii_blurred ? 'Privacy redaction applied' : 'Privacy checked — review image';
  if (negative) {
    announceResult($('negative-result')); return;
  }
  $('download-photo-btn').disabled = !image.hasAttribute('src');
  const vlm = data.vlm_result || {};
  const severity = String(vlm.severity || '').toLowerCase();
  const badge = $('severity-badge');
  const levels = { high: ['error','High priority'], medium: ['warning','Moderate waste'], low: ['success','Low priority'] };
  const [kind, description] = levels[severity] || ['neutral','Severity unavailable'];
  badge.className = 'pill ' + kind; badge.textContent = description;
  const confidence = vlm.confidence === null || vlm.confidence === undefined || vlm.confidence === '' ? NaN : Number(vlm.confidence);
  const confidenceValid = Number.isFinite(confidence) && confidence >= 0 && confidence <= 1;
  $('confidence-row').classList.toggle('hidden', !confidenceValid);
  if (confidenceValid) {
    const percent = Math.round(confidence * 100);
    $('confidence-val').textContent = percent + '%';
    $('confidence-meter').style.width = percent + '%';
  }
  const rawTypes = vlm.waste_types;
  const types = Array.isArray(rawTypes) ? rawTypes : rawTypes ? [rawTypes] : [];
  $('waste-tags').replaceChildren();
  (types.length ? types : ['Not specified']).forEach(type => {
    const span = document.createElement('span'); span.className = 'tag'; span.textContent = String(type); $('waste-tags').appendChild(span);
  });
  const auth = data.authority || {};
  const matchType = String(auth.match_type || '');
  const isWard = matchType === 'ward';
  const isCentral = matchType === 'central_fallback';
  $('jurisdiction-name').textContent = auth.municipality_name || 'Authority not identified';
  $('ward-name').textContent = isWard ? `Ward ${auth.ward_number || 'N/A'}: ${auth.ward_name || 'Local area'}` : (auth.ward_name || '');
  $('match-basis').textContent = isWard ? 'Matched by ward boundary' : isCentral ? 'Unmapped area — national grievance fallback' : matchType ? 'Matched via ' + matchType.replace(/_/g, ' ') : 'Routing method unavailable';
  const tier = $('routing-tier-badge'), conf = String(auth.confidence || '').toLowerCase();
  const tierNumber = auth.routing_tier;
  tier.className = 'pill ' + (conf === 'high' ? 'success' : conf === 'low' ? 'warning' : 'neutral');
  tier.textContent = [tierNumber ? 'Tier ' + tierNumber : '', conf ? conf + ' confidence' : ''].filter(Boolean).join(' · ');
  tier.classList.toggle('hidden', !tier.textContent);
  const warning = $('routing-review-warning');
  warning.textContent = !auth.sanitary_inspector_email
    ? 'No verified municipal email is configured for this location. Add a recipient in Gmail or use the linked portal.'
    : auth.needs_manual_review ? 'Verify the suggested recipient before sending. This location has been flagged for manual review.' : '';
  warning.classList.toggle('hidden', !warning.textContent);
  $('officer-label').textContent = isWard ? 'Sanitary officer' : 'Office email';
  $('officer-email').textContent = auth.sanitary_inspector_email || 'Not configured';
  $('officer-helpline').textContent = auth.helpline || '';
  $('helpline-row').classList.toggle('hidden', !auth.helpline);
  const website = $('municipal-website');
  if (typeof auth.website === 'string' && /^https?:\/\//i.test(auth.website)) {
    website.href = auth.website; website.classList.remove('hidden');
  } else { website.removeAttribute('href'); website.classList.add('hidden'); }
  const coords = Number.isFinite(Number(auth.latitude)) && Number.isFinite(Number(auth.longitude)) && auth.latitude != null && auth.longitude != null
    ? `${auth.latitude}, ${auth.longitude}` : `${$('lat-input').value}, ${$('lon-input').value}`;
  $('resolved-address-text').textContent = auth.formatted_address || auth.resolved_address || coords;
  $('complaint-textarea').value = data.draft?.body || '';
  updateDraftCount();
  if (data.duplicate_detected) {
    const dist = Number.isFinite(Number(data.duplicate_distance_meters))
      ? ` (~${Number(data.duplicate_distance_meters).toFixed(1)} m away)`
      : '';
    showGlobalNotice(`Heads up: an active waste report already exists nearby${dist}. You can still submit if the issue persists or worsened.`);
  } else {
    hideGlobalNotice();
  }
  hideEmailStatus(); updateGmailNote();
  announceResult($('positive-result'));
}
function announceResult(card) {
  updateProgress();
  requestAnimationFrame(() => {
    card.focus({ preventScroll: true });
    card.scrollIntoView({ behavior: 'smooth', block: 'start' });
  });
}

// Gmail integration. Do not claim creation or sending until the user reviews Gmail.
function checkUrlAuthStatus() {
  const params = new URLSearchParams(location.search);
  const error = params.get('error');
  if (!error) return;
  const messages = {
    oauth_denied: 'Google sign-in was cancelled.', access_denied: 'Google sign-in was cancelled.',
    report_expired: 'Your report session expired. Prepare the report again.',
    draft_failed: 'Gmail could not create a draft. Please try again.',
    unconfigured: 'Gmail integration is not configured on this server.'
  };
  showGlobalNotice(messages[error] || 'Gmail returned a notice. Prepare your report again or retry the draft workflow.');
}
async function refreshGmailStatus() {
  const request = ++state.gmailStatusRequest;
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 8000);
  try {
    const response = await fetch(`${API_BASE}/auth/google/status`, { credentials: 'same-origin', signal: controller.signal });
    if (!response.ok) throw new Error('Status unavailable');
    const status = await response.json();
    if (request !== state.gmailStatusRequest) return;
    state.gmailConfigured = Boolean(status.configured);
    state.gmailConnected = Boolean(status.connected);
    state.gmailEmail = status.email || null;
  } catch (error) {
    if (request !== state.gmailStatusRequest) return;
    state.gmailConfigured = null;
    console.warn('Gmail status unavailable:', error);
  } finally {
    clearTimeout(timeout);
  }
  updateGmailNote();
}
function updateGmailNote() {
  if (!$('gmail-account-note')) return;
  const reportReady = !!(state.currentResponse?.report_id && state.currentResponse?.draft);
  $('btn-gmail').disabled = state.gmailPending || !reportReady || state.gmailConfigured === false;
  $('gmail-account-note').textContent = !reportReady
    ? 'Gmail becomes available when the server returns a prepared report.'
    : state.gmailConfigured === false ? 'Gmail is not configured on the server. Copy or download your complaint instead.'
    : state.gmailConfigured === null ? 'Gmail availability has not been confirmed. You can retry or copy the draft.'
    : state.gmailConnected ? (state.gmailEmail ? `Connected as ${state.gmailEmail}. Review the draft in Gmail before sending.` : 'Gmail connected. Review the draft before sending.')
    : 'You may be asked to sign in with Google to create the draft.';
}
async function sendViaGmail() {
  if (state.gmailPending) return;
  const report = state.currentResponse;
  if (!report?.report_id || !report?.draft) { showEmailStatus('Prepare a report first.', false); return; }
  if (state.gmailConfigured === false) { showEmailStatus('Gmail is not configured on this server. Copy or download the draft instead.', false); return; }
  const body = $('complaint-textarea').value;
  if (!body.trim()) { showEmailStatus('Enter a complaint before creating a draft.', false); return; }
  // Open synchronously to avoid popup blocking; detach opener AFTER assigning URL so browsers don't leave a blank tab.
  let tab = window.open('about:blank', '_blank');
  state.gmailPending = true;
  state.gpsRequest++;
  $('report-fields').disabled = true; $('submit-btn').disabled = true; $('reset-btn').disabled = true;
  state.marker?.dragging?.disable();
  $('complaint-textarea').readOnly = true;
  updateGmailNote();
  showEmailStatus('Saving your complaint and opening Gmail…', true, true);
  const saveController = new AbortController();
  const saveTimeout = setTimeout(() => saveController.abort(), 15000);
  try {
    if (state.gmailConfigured === null) {
      await refreshGmailStatus();
      if (!state.gmailConfigured) throw new Error('Gmail is unavailable. You can copy or download your complaint.');
    }
    const response = await fetch(`${API_BASE}/api/reports/${encodeURIComponent(report.report_id)}/draft`, {
      method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ body }), signal: saveController.signal
    });
    if (!response.ok) throw new Error('Could not save your edited complaint. Please retry before opening Gmail.');
    const target = `${API_BASE}/auth/google/start?report_id=${encodeURIComponent(report.report_id)}`;
    if (tab && !tab.closed) {
      tab.location.href = target;
      try { tab.opener = null; } catch (_) {}
      showEmailStatus('Gmail sign-in or draft flow opened. Review the draft and attachments there before sending.', true);
    }
    else window.location.assign(target);
  } catch (error) {
    try { tab?.close(); } catch (_) {}
    showEmailStatus(error.name === 'AbortError' ? 'Saving the complaint timed out. Please retry.' : error.message, false);
  } finally {
    clearTimeout(saveTimeout);
    state.gmailPending = false;
    $('report-fields').disabled = false; $('submit-btn').disabled = false; $('reset-btn').disabled = false;
    state.marker?.dragging?.enable();
    $('complaint-textarea').readOnly = false;
    $('locate-btn').disabled = false;
    $('locate-btn').innerHTML = '<span aria-hidden="true">⌖</span> Use my location';
    updateGmailNote();
  }
}
function showEmailStatus(message, ok, pending = false) {
  $('email-status').textContent = message;
  $('email-status').className = 'notice ' + (pending ? 'info' : ok ? 'success' : 'error');
}
function hideEmailStatus() { $('email-status').textContent = ''; $('email-status').className = 'notice hidden'; }

// Copy, download and feedback.
async function copyComplaintText() {
  const textarea = $('complaint-textarea');
  if (!textarea.value.trim()) { showToast('There is no complaint text to copy.'); return; }
  try {
    if (navigator.clipboard && window.isSecureContext) await navigator.clipboard.writeText(textarea.value);
    else {
      textarea.focus(); textarea.select();
      if (!document.execCommand('copy')) throw new Error('Clipboard unavailable');
    }
    $('copy-btn-text').textContent = 'Copied!';
    showToast('Complaint copied to clipboard.');
    setTimeout(() => { $('copy-btn-text').textContent = 'Copy'; }, 1800);
  } catch (_) {
    textarea.focus(); textarea.select();
    showToast('Select and copy the complaint text manually.');
  }
}
function updateDraftCount() { $('draft-count').textContent = `${$('complaint-textarea').value.length.toLocaleString()} characters`; }
function downloadFile(url, filename, revoke = false) {
  const link = document.createElement('a'); link.href = url; link.download = filename; document.body.appendChild(link); link.click(); link.remove();
  if (revoke) setTimeout(() => URL.revokeObjectURL(url), 1000);
}
function downloadComplaint() {
  const text = $('complaint-textarea').value;
  if (!text.trim()) { showToast('No complaint text to download.'); return; }
  downloadFile(URL.createObjectURL(new Blob([text], { type: 'text/plain;charset=utf-8' })), 'civic-waste-complaint.txt', true);
}
function downloadEvidence() {
  const src = $('sanitized-img').getAttribute('src');
  if (!src) { showToast('No processed photo available.'); return; }
  downloadFile(src, 'processed-waste-evidence.jpg');
}
function showError(title, message) {
  $('error-title').textContent = title;
  $('error-message').textContent = message;
  $('error-banner').classList.remove('hidden');
  $('error-banner').scrollIntoView({ behavior: 'smooth', block: 'center' });
  $('error-banner').focus({ preventScroll: true });
}
function dismissError() { $('error-banner').classList.add('hidden'); }
function showGlobalNotice(message) { $('global-notice-text').textContent = message; $('global-notice').classList.remove('hidden'); }
function hideGlobalNotice() { $('global-notice').classList.add('hidden'); }
function showToast(message) {
  clearTimeout(state.toastTimer);
  $('toast').textContent = message;
  $('toast').classList.remove('hidden');
  state.toastTimer = setTimeout(() => $('toast').classList.add('hidden'), 3500);
}
