// Shared by the browser worker and deterministic tests. No runtime dependencies.
export function scalar(value) {
  if (value == null) return '';
  return Array.isArray(value) ? value.join(' · ') : String(value);
}

const normalized = value => scalar(value).toLocaleLowerCase().trim();
const includes = (value, query) => !query || normalized(value).includes(normalized(query));
const nonempty = value => value !== undefined && value !== null && value !== '';

export function genres(record) {
  for (const raw of [record.genres_json, record.facet_genres_json]) {
    if (Array.isArray(raw) && raw.length) return raw.map(scalar);
    if (typeof raw === 'string') {
      try { const parsed = JSON.parse(raw); if (Array.isArray(parsed) && parsed.length) return parsed.map(scalar); } catch { /* legacy export */ }
    }
  }
  return ['primary_genre', ...Array.from({length: 7}, (_, i) => `genre_${i + 2}`)]
    .map(key => record[key]).filter(nonempty).map(scalar);
}

export function primaryGenre(record) {
  return record.primary_genre || genres(record)[0] || record.facet_primary_genre || '';
}

export function classificationValue(record, field) {
  return Object.hasOwn(record, `facet_${field}`) ? record[`facet_${field}`] : record[field];
}

export function historicalSnapshotNotice(metadata) {
  if (!metadata || typeof metadata !== 'object' || !metadata.published_at) return null;
  const published = new Date(metadata.published_at);
  const publication = Number.isNaN(published.valueOf()) ? 'unknown' : published.toISOString().slice(0, 10);
  let sourceURL = '';
  try {
    const parsed = new URL(metadata.dataset_url);
    if (parsed.protocol === 'https:' && ['www.kaggle.com','kaggle.com'].includes(parsed.hostname) && parsed.pathname.startsWith('/datasets/')) sourceURL = parsed.href;
  } catch { /* metadata without a usable source link */ }
  return {
    title: `${scalar(metadata.snapshot_label) || 'Historical'} snapshot · published ${publication}`,
    description: `Historical public data from ${scalar(metadata.provider) || 'a third-party source'}. The observation date is unknown. Snapshot records are unverified until individually checked against Metal-Archives; this is not a complete, current mirror.`,
    progress: metadata.complete === true ? 'Snapshot import finished. This does not establish live catalog completeness.' : 'Snapshot import is in progress. You can search the records imported so far.',
    sourceURL,
  };
}

export function albumSnapshotNotice(metadata) {
  if (!metadata || typeof metadata !== 'object') return null;
  const published = new Date(metadata.published_at || '');
  const publication = Number.isNaN(published.valueOf()) ? 'unknown' : published.toISOString().slice(0, 10);
  let sourceURL = '';
  try {
    const parsed = new URL(metadata.dataset_url);
    if (parsed.protocol === 'https:' && parsed.hostname === 'huggingface.co' && parsed.pathname.startsWith('/datasets/')) sourceURL = parsed.href;
  } catch { /* source metadata may lack a usable public link */ }
  return {
    title: `Albums / releases · source published ${publication}`,
    description: `Album metadata from ${scalar(metadata.provider) || 'a third-party dataset'}. Publication is not the Metal-Archives observation date. Records await direct verification; release year, type, and other fields may be unknown.`,
    progress: metadata.complete === true ? 'Album snapshot import finished. Current catalog coverage remains unknown.' : 'Album import is in progress. Imported releases are searchable now.',
    sourceURL,
  };
}

export function todayISO(now = new Date()) {
  // Calendar dates are compared in the viewer's local timezone, without shifting
  // a date-only announcement across midnight through UTC conversion.
  return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(now.getDate()).padStart(2, '0')}`;
}

function validDay(value) {
  if (typeof value !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return '';
  const parsed = new Date(value + 'T00:00:00Z');
  return !Number.isNaN(parsed.valueOf()) && parsed.toISOString().slice(0, 10) === value ? value : '';
}

export function upcomingDate(record) {
  return validDay(record.expected_release_date) || validDay(record.release_date);
}

export function isHiddenCalendarRecord(record) {
  if (/^hmq:/i.test(scalar(record.entity_id)) || /heavy\s*music\s*hq/i.test(scalar(record.source_system))) return true;
  try { return /(^|\.)heavymusichq\.com$/i.test(new URL(record.source_url || record.ma_url).hostname); }
  catch { return false; }
}

export function isMetalArchivesRelease(record) {
  if (!['release', 'upcoming'].includes(record.entity_type) || isHiddenCalendarRecord(record)) return false;
  if (record.source_system && normalized(record.source_system) !== 'metal-archives') return false;
  const id = scalar(record.entity_id);
  if (!/^[1-9][0-9]{0,29}$/.test(id)) return false;
  try {
    const url = new URL(safeSourceURL(record.source_url || record.ma_url));
    const parts = url.pathname.replace(/^\/+|\/+$/g, '').split('/');
    return [2, 4].includes(parts.length) && parts[0] === 'albums' && parts.at(-1) === id && parts.every(part => part && !['.', '..'].includes(part));
  } catch { return false; }
}

export function isPublicRecord(record) {
  return !isHiddenCalendarRecord(record) && (record.entity_type !== 'upcoming' || isMetalArchivesRelease(record));
}

export function isUpcoming(record, asOf = todayISO()) {
  if (!isMetalArchivesRelease(record)) return false;
  const flagged = [true, 1, '1', 'true'].includes(record.is_upcoming);
  if (!flagged) return false;
  const expired = ['released', 'expired', 'cancelled', 'canceled', 'removed', 'missing', 'date_passed_unconfirmed', 'withdrawn_from_calendar'];
  if (['lifecycle_status', 'listing_status', 'release_status', 'upcoming_status', 'active_status'].some(key => expired.includes(normalized(record[key])))) return false;
  const scheduled = upcomingDate(record);
  return Boolean(scheduled && scheduled >= (validDay(asOf) || todayISO()));
}

export function upcomingKey(record) {
  return [upcomingDate(record) || '9999-12-31', scalar(record.entity_type), scalar(record.entity_id)];
}

export function compareUpcomingKeys(left, right) {
  for (let index = 0; index < 3; index++) {
    if (left[index] < right[index]) return -1;
    if (left[index] > right[index]) return 1;
  }
  return 0;
}

export function safeSourceURL(value) {
  try {
    const url = new URL(value);
    if (url.protocol !== 'https:' || url.username || url.password || (url.port && url.port !== '443')) return '';
    const archive = ['www.metal-archives.com', 'metal-archives.com'].includes(url.hostname) && !url.pathname.startsWith('/board');
    return archive ? url.href : '';
  } catch { return ''; }
}

export function recordProvenance(record) {
  return {
    idLabel: record.entity_type === 'upcoming' ? 'Metal-Archives release ID' : record.entity_type === 'release' ? 'Release ID' : 'ID',
    sourceName: record.entity_type === 'upcoming' ? 'Metal-Archives' : scalar(record.source_system),
    sourceURL: safeSourceURL(record.source_url || record.ma_url),
  };
}

export function upcomingSourceState(feed, latest = {}) {
  const metalArchives = feed && (feed.requested_source === 'metal_archives' || feed.source_system === 'Metal-Archives');
  let status = metalArchives ? feed.status : (latest.website_status === 'blocked' ? 'blocked' : 'unavailable');
  if (!['success', 'partial', 'blocked', 'unavailable', 'error', 'disabled'].includes(status)) status = 'unavailable';
  const messages = {
    success: 'The latest Metal-Archives upcoming refresh succeeded. Source dates may change.',
    partial: 'The latest Metal-Archives upcoming refresh was partial. Previously imported records may be out of date.',
    blocked: 'Metal-Archives access is blocked. No current source refresh is available; previously imported records may be out of date.',
    unavailable: 'Metal-Archives upcoming releases are unavailable. No successful source refresh has been reported.',
    error: 'The Metal-Archives upcoming refresh failed. Previously imported records may be out of date.',
    disabled: 'The Metal-Archives upcoming refresh is disabled. Previously imported records may be out of date.',
  };
  return {status, message:messages[status], attemptedAt:metalArchives ? feed.attempted_at || feed.checked_at : null,
    lastSuccessAt:metalArchives ? feed.last_success_at : null};
}

export function runStatusNotice(latest = {}, upcomingFeed) {
  if (!['partial', 'failed', 'blocked'].includes(latest.status)) return '';
  let errors = latest.error_summary;
  if (typeof errors === 'string') {
    try { errors = JSON.parse(errors); } catch { /* legacy plain text */ }
  }
  const messages = (Array.isArray(errors) ? errors : [errors]).map(error => {
    if (typeof error === 'string') return error.trim();
    if (error && typeof error === 'object') return [error.message, error.error, error.reason].find(value => typeof value === 'string') || '';
    return '';
  }).filter(message => message && !/heavy\s*music\s*hq|heavymusichq|hmq:/i.test(message)).slice(0, 3);
  const sourcesUnchecked = ['api_status', 'website_status'].every(key => !latest[key] || ['not_checked', 'skipped', 'disabled'].includes(latest[key]));
  const state = upcomingSourceState(upcomingFeed, latest);
  if (latest.upcoming_feed_status === 'success' && state.status === 'success' && latest.sheets_status === 'failed' && sourcesUnchecked && !messages.length) {
    return 'Metal-Archives upcoming releases refreshed; Google Sheets reporting not connected. Catalog data is available here.';
  }
  const feed = latest.upcoming_feed_status || upcomingFeed ? ` Metal-Archives upcoming source: ${state.status}.` : '';
  return `Latest synchronization is ${latest.status}.${feed} Previously imported data is retained. ${messages.join('; ') || 'See source status and review items for details.'}`;
}

export function needsClassification(record) {
  return !nonempty(classificationValue(record, 'ecommerce_primary_class')) ||
    ['unmapped', 'unreviewed', 'needs_review', 'pending', 'conflict', 'missing'].includes(normalized(classificationValue(record, 'classification_status')));
}

function related(record, type) {
  const fields = {
    band: ['band_name', 'band_id', 'band_names', 'band_ids', 'band', 'facet_band_name', 'facet_band_id'],
    release: ['release_title', 'release_name', 'release_id', 'album_title', 'album_id', 'facet_release_title', 'facet_release_id'],
    song: ['song_title', 'song_name', 'song_id', 'ma_song_id'],
    label: ['label_name', 'label_id', 'label_names', 'label_ids', 'facet_label_name', 'facet_label_id'],
    artist: ['artist_name', 'artist_id', 'artist_names', 'artist_ids'],
  }[type];
  const values = fields.map(key => record[key]);
  if (record.entity_type === type || (type === 'release' && record.entity_type === 'upcoming')) values.push(record.name, record.title, record.entity_id);
  if (record.source_entity_type === type) values.push(record.source_entity_name, record.source_entity_id);
  if (record.target_entity_type === type) values.push(record.target_entity_name, record.target_entity_id);
  for (const linked of Array.isArray(record.related_entities) ? record.related_entities : []) {
    if (linked?.entity_type === type) values.push(linked.name, linked.entity_id);
  }
  return values.map(scalar).join(' ');
}

export function matches(record, filters = {}) {
  if (!isPublicRecord(record)) return false;
  if (filters.entity_type && record.entity_type !== filters.entity_type) return false;
  if (!includes([record.name, record.title, record.entity_id], filters.name)) return false;
  for (const type of ['band', 'release', 'song', 'label', 'artist']) {
    if (!includes(related(record, type), filters[type])) return false;
  }
  const ordered = genres(record);
  if (!includes(primaryGenre(record), filters.primary_genre)) return false;
  if (filters.any_genre && !ordered.some(value => includes(value, filters.any_genre))) return false;
  if (filters.genre_position) {
    const position = Number(filters.genre_position);
    if (!Number.isInteger(position) || position < 1 || !ordered[position - 1]) return false;
    if (!includes(ordered[position - 1], filters.position_genre)) return false;
  } else if (filters.position_genre && !ordered.some(value => includes(value, filters.position_genre))) return false;
  for (const key of ['country', 'location', 'release_type']) {
    if (!includes(record[key] || record[`facet_${key}`], filters[key])) return false;
  }
  if (!includes(classificationValue(record, 'ecommerce_primary_class'), filters.ecommerce_primary_class)) return false;
  if (!includes(record.band_status || record.facet_band_status || record.status, filters.status)) return false;
  for (const [prefix, key] of [['formed', 'formed_in'], ['release', 'release_year']]) {
    const year = Number.parseInt(record[key] || record[`facet_${key}`] || (prefix === 'release' ? scalar(record.release_date || record.expected_release_date).slice(0, 4) : ''), 10);
    if (filters[`${prefix}_from`] && (!Number.isFinite(year) || year < Number(filters[`${prefix}_from`]))) return false;
    if (filters[`${prefix}_to`] && (!Number.isFinite(year) || year > Number(filters[`${prefix}_to`]))) return false;
  }
  if (filters.upcoming && (isUpcoming(record, filters.as_of_date) !== (filters.upcoming === 'yes'))) return false;
  if (filters.needs_classification && !needsClassification(record)) return false;
  if (filters.changed_since) {
    const changed = Date.parse(record.facet_last_changed_at || record.last_changed_at || record.changed_at || '');
    const since = Date.parse(filters.changed_since);
    if (!Number.isFinite(changed) || !Number.isFinite(since) || changed < since) return false;
  }
  if (filters.query) {
    const searchValues = [record.name, record.title, record.entity_id, record.country || record.facet_country, record.location || record.facet_location,
      primaryGenre(record), ...ordered, classificationValue(record, 'ecommerce_primary_class'), classificationValue(record, 'ecommerce_secondary_tags'),
      ...['band', 'release', 'song', 'label', 'artist'].map(type => related(record, type))];
    if (!includes(searchValues, filters.query)) return false;
  }
  return true;
}

export const CSV_FIELDS = ['entity_type', 'entity_id', 'name', 'band_id', 'band_name', 'release_title', 'release_year', 'release_type', 'primary_genre',
  'genres_raw', 'genres_json', 'secondary_genres', 'facet_primary_genre', 'facet_genres_json', 'genre_origin', 'genre_source_url',
  'ecommerce_primary_class', 'facet_ecommerce_primary_class', 'country', 'location', 'label_name', 'release_date',
  'expected_release_date', 'lifecycle_status', 'source_system', 'source_checked_at',
  'last_checked', 'verification_status', 'classification_status', 'source_url'];

export function csvCell(value) {
  let result = scalar(value);
  // Prevent spreadsheet formula execution, including whitespace-prefixed formulas.
  if (/^[\s\u0000-\u001f]*[=+@-]/.test(result)) result = "'" + result;
  return '"' + result.replaceAll('"', '""') + '"';
}

export function csvRow(record) {
  return CSV_FIELDS.map(key => csvCell(record[key])).join(',') + '\r\n';
}

export function safeDataURL(path, baseURL) {
  const base = new URL(baseURL);
  const result = new URL(path, base);
  if (result.origin !== base.origin || !result.pathname.startsWith(base.pathname) || !['http:', 'https:'].includes(result.protocol)) {
    throw new Error('Data files must stay inside the catalog data directory.');
  }
  return result.href;
}
