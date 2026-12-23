// One shared backend selector for public COMPS and the admin panel.
// Blank URL = existing GitHub-hosted files; configured URL = R2 only.
let settingsTask;
async function fetchJson(url, cache = 'no-store') {
  const response = await fetch(url, {cache, credentials: 'omit'});
  if (!response.ok) throw new Error(`Data unavailable (HTTP ${response.status})`);
  return response.json();
}
async function backend() {
  if (!settingsTask) {
    settingsTask = fetchJson(new URL('./live-data.json', import.meta.url))
      .then(settings => {
        const value = settings.url;
        if (typeof value !== 'string' || (value && !/^https:\/\/[a-zA-Z0-9.-]+(?::[0-9]+)?\/?$/.test(value))) {
          throw new Error('Invalid live data endpoint');
        }
        return value.replace(/\/$/, '');
      }).catch(error => { settingsTask = null; throw error; });
  }
  return settingsTask;
}
export async function isR2Backend() { return Boolean(await backend()); }
async function manifest(url) {
  const m = await fetchJson(url + '/manifest.json');
  if (m.schema !== 1 || !/^rosters\/[a-f0-9]{64}\.json$/.test(m.roster_key || '') ||
      typeof m.config?.enabled !== 'boolean' || !Array.isArray(m.config.competitions) ||
      !m.refresh_state || typeof m.refresh_state !== 'object') throw new Error('Invalid live data manifest');
  return m;
}
export async function readActiveConfig() {
  const url = await backend();
  return url ? (await manifest(url)).config : fetchJson(new URL('./config.json', import.meta.url));
}
export async function readPublishedRoster(previousKey = '') {
  const url = await backend();
  if (!url) return {key: '', roster: await fetchJson(new URL('./athletes.json', import.meta.url), 'no-cache')};
  const m = await manifest(url);
  if (m.roster_key === previousKey) return {key: previousKey, roster: null};
  const roster = await fetchJson(url + '/' + m.roster_key, 'default');
  if (!Array.isArray(roster.athletes)) throw new Error('Invalid live athlete dataset');
  return {key: m.roster_key, roster};
}
