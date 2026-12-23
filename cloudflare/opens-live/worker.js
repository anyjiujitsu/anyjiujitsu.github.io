// Dedicated read-only data Worker. The R2 bucket stays private.
// Only public COMPS data is served; no credentials or write endpoint.
export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const key = url.pathname.slice(1);
    const headers = new Headers({
      'Access-Control-Allow-Origin': '*',
      'Access-Control-Allow-Methods': 'GET, HEAD, OPTIONS',
      'Content-Type': 'application/json; charset=utf-8',
      'X-Content-Type-Options': 'nosniff',
      'Cache-Control': 'no-store',
    });
    if (request.method === 'OPTIONS') return new Response(null, {status: 204, headers});
    if (!['GET', 'HEAD'].includes(request.method)) return new Response(null, {status: 405, headers});
    if (key !== 'manifest.json' && !/^rosters\/[a-f0-9]{64}\.json$/.test(key)) {
      return new Response(null, {status: 404, headers});
    }
    try {
      const object = request.method === 'HEAD' ? await env.OPENS_DATA.head(key) : await env.OPENS_DATA.get(key);
      if (!object) return new Response(null, {status: 404, headers});
      // Manifest must never be cached; content-addressed roster versions are immutable.
      if (key !== 'manifest.json') headers.set('Cache-Control', 'public, max-age=31536000, immutable');
      headers.set('ETag', object.httpEtag);
      return new Response(request.method === 'HEAD' ? null : object.body, {headers});
    } catch (error) {
      console.error('R2 read failed', error?.name);
      return new Response(null, {status: 503, headers});
    }
  }
};
