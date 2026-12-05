// markets.hankyung.com 의 SSR 상태(window.__NUXT__)에서 오늘의 리포트를 추출한다.
const fs = require('fs'), vm = require('vm');
const html = fs.readFileSync(process.argv[2], 'utf8');
const i = html.indexOf('window.__NUXT__=');
if (i < 0) { console.log('[]'); process.exit(0); }
const j = html.indexOf('</script>', i);
const code = html.slice(i, j).trim();
const ctx = { window: {}, document: {}, navigator: { userAgent: 'node' }, console };
vm.createContext(ctx);
vm.runInContext(code, ctx);
const state = ctx.window.__NUXT__ || {};
const out = [];
for (const section of (state.data || [])) {
  for (const key of ['todayReports', 'topReports']) {
    for (const r of (section[key] || [])) {
      out.push({
        date: r.REPORT_DATE,
        code: (r.BUSINESS_CODE || '').trim(),
        name: r.BUSINESS_NAME,
        title: (r.REPORT_TITLE || '').trim(),
        broker: r.OFFICE_NAME,
        analyst: r.REPORT_WRITER,
        opinion: r.GRADE_VALUE,
        target: r.TARGET_STOCK_PRICES,
        old_target: r.OLD_TARGET_STOCK_PRICES,
        change: r.CHANGE_STOCK_PRICES,
        idx: r.REPORT_IDX,
        source: 'markets'
      });
    }
  }
}
console.log(JSON.stringify(out));
