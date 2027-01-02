// node check.js: judges every company with the real page code and opens one price chart. Exit 0 = safe to upload.
const { chromium } = require('playwright'), http = require('http'), fs = require('fs'), path = require('path');
const srv = http.createServer((q, r) => {
  const f = path.join(__dirname, q.url === '/' ? 'index.html' : q.url.split('?')[0]);
  if (!fs.existsSync(f)) return r.writeHead(404).end();
  let t = fs.readFileSync(f);
  if (f.endsWith('app.js')) { t = String(t); const i = t.lastIndexOf('if (self.claude?.hot?.ready)'); t = t.slice(0, i) + 'Object.assign(self,{names,codeOf,verdict,checks,tests,quiz});\n' + t.slice(i); }
  r.writeHead(200, { 'content-type': f.endsWith('.js') ? 'text/javascript' : 'text/html; charset=utf-8' }).end(t);
}).listen(0, '127.0.0.1', async () => {
  const b = await chromium.launch(), p = await b.newPage(), errors = [];
  p.on('pageerror', e => errors.push(e.message));
  await p.addInitScript(() => localStorage.setItem('kigyo-v1', JSON.stringify({ L: { a: { id: 'a', name: '三菱商事株式会社', status: 0, due: '', what: '', memo: '', role: '', made: 1 } }, ME: { me: '', want: '', at: 0 } })));
  await p.goto(`http://127.0.0.1:${srv.address().port}/`);
  await p.waitForFunction(() => self.FS && self.COMPANIES, null, { timeout: 20000 });
  const r = await p.evaluate(() => {
    const out = {}, bad = [], list = names().filter(x => x.code && FS[x.code]);
    for (const x of list) try {
      const c = { id: 'x', name: x.name }, v = verdict(c);
      out[v.w] = (out[v.w] || 0) + 1;
      if (codeOf(c) !== x.code || /NaN|undefined|Infinity/.test(JSON.stringify([checks(c), tests(c)]) + quiz(c))) bad.push(x.code);
    } catch (e) { bad.push(x.code + e.message); }
    return { n: list.length, out, bad };
  });
  await p.click(':is(#chips,#pool) [data-go=a]', { force: true }); await p.click('.tile[data-sec=s-inv]'); await p.waitForTimeout(500);
  const chart = await p.innerText('.stock .mute >> nth=1');
  console.log(JSON.stringify(r), chart, errors);
  await b.close(); srv.close();
  process.exit(!errors.length && !r.bad.length && r.n > 3500 && (r.out['数字が足りない'] || 0) < 60 && /J-Quants/.test(chart) ? 0 : 1);
});
process.on('unhandledRejection', e => { console.error(e); process.exit(1); });
