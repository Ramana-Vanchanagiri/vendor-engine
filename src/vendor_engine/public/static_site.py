"""Static snapshot of the demo: index.html + data.json, hostable on any static host (Netlify, GitHub Pages...).

Filtering and the CSV download run in the visitor's browser. No server, no database and no Google calls are involved,
so nothing can be abused to spend budget. Only the same fields as the live demo are exported (name, phone, address,
area, categories). The page is marked noindex so search engines don't list it.
"""
import json
import re
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy.orm import Session

from vendor_engine.public.app import PAGE, _find, filter_options
from vendor_engine.settings import settings

SHIM = r"""<script>
/* STATIC MODE: answers the page's /api/ calls from data.json, in the browser. */
(()=>{const real=window.fetch.bind(window);let D=null;
const load=async()=>D||(D=await (await real('data.json')).json());
const n=s=>(s||'').toLowerCase();
function filt(p){let v=D.vendors;const L=p.getAll('locality').map(n),C=p.getAll('category'),q=n(p.get('q')).trim();
 if(L.length)v=v.filter(x=>L.includes(n(x.locality)));
 if(C.length)v=v.filter(x=>x.category_slugs.some(s=>C.includes(s)));
 if(q)v=v.filter(x=>n(x.name).includes(q)||x.categories.some(c=>n(c).includes(q)));
 return v}
const json=o=>new Response(JSON.stringify(o),{headers:{'Content-Type':'application/json'}});
window.fetch=async(u,o)=>{if(typeof u!=='string'||!u.startsWith('/api/'))return real(u,o);
 await load();const url=new URL(u,location.href);
 if(url.pathname==='/api/filters')return json(D.filters);
 if(url.pathname==='/api/vendors'){const v=filt(url.searchParams),cap=200;
  return json({results:v.slice(0,cap).map(({category_slugs,...r})=>r),truncated:v.length>cap,limit:cap})}
 return new Response('Not found',{status:404})};
const safe=v=>{v=v||'';if(/^\+?\d[\d ]*(; \+?\d[\d ]*)*$/.test(v))return v;return v&&'=+-@\t\r'.includes(v[0])?"'"+v:v};
const cell=v=>'"'+safe(v).replace(/"/g,'""')+'"';
window.downloadCsv=async q=>{await load();const p=new URLSearchParams(q);
 if(!(p.get('all')||p.getAll('locality').length||p.getAll('category').length||(p.get('q')||'').trim()))return;
 const rows=filt(p).slice(0,1000),head=['Name','Phone','Address','Locality','Category'];
 const lines=[head.map(cell).join(',')].concat(rows.map(r=>[r.name,r.phones.join('; '),r.address,r.locality,r.categories.join('; ')].map(cell).join(',')));
 const blob=new Blob(['﻿'+lines.join('\r\n')],{type:'text/csv;charset=utf-8'});
 const a=document.createElement('a');a.href=URL.createObjectURL(blob);a.download='vendors.csv';document.body.appendChild(a);a.click();a.remove()}})();
</script>
"""


_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_TOKEN = re.compile(r"^([A-Za-z0-9_-]+)")

BOT_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex"><title>__TOKEN__ crawler information</title>
<style>body{font:16px/1.6 system-ui,sans-serif;max-width:680px;margin:40px auto;padding:0 16px;color:#17202e}h1{font-size:24px}code{background:#eef2fb;padding:1px 6px;border-radius:4px}</style></head><body>
<h1>About the <code>__TOKEN__</code> crawler</h1>
<p>This is a small crawler that builds a directory of interior-trade businesses in Hyderabad (plywood, laminate, hardware, glass and similar suppliers).
It is operated by an individual, not a company.</p>
<h2>What it collects</h2>
<p>Only what a business publishes on its own public website for customers: the business name, phone numbers, the business address and the kinds of products it sells.
It does not log in anywhere, fill in forms, bypass blocks or CAPTCHAs, or collect anything private.</p>
<h2>How it behaves</h2>
<ul><li>It reads <code>robots.txt</code> first and obeys it.</li><li>At most one request every two seconds per site, and a small number of pages per site.</li>
<li>It stops visiting a site that returns 403 or 429.</li><li>It identifies itself with this user agent and a contact address.</li></ul>
<h2>Block it or ask for removal</h2>
<p>To block it, add this to your <code>robots.txt</code>:</p>
<pre><code>User-agent: __TOKEN__
Disallow: /</code></pre>
<p>To have your business removed from the directory, or to correct a detail, email <a href="mailto:__EMAIL__">__EMAIL__</a> with your website address. It will be removed on request.</p>
</body></html>
"""


def build_static_site(session: Session, out: Path) -> dict:
    import html

    out.mkdir(parents=True, exist_ok=True)
    vendors = _find(session, None, None, None, 10_000, with_slugs=True)
    data = {"generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "filters": filter_options(session), "vendors": vendors}
    (out / "data.json").write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")))
    page = (PAGE.replace("__NAME__", html.escape(settings.demo_name)).replace("__TAGLINE__", html.escape(settings.demo_tagline))
            .replace("<script>\nconst $=", SHIM + "<script>\nconst $=", 1)
            .replace("<head>", '<head><meta name="robots" content="noindex,nofollow">', 1))
    (out / "index.html").write_text(page)
    email = _EMAIL.search(settings.user_agent)
    token = _TOKEN.match(settings.user_agent)
    if email and token:   # the page the crawler's User-Agent points to; omitted when no contact is configured
        (out / "bot.html").write_text(BOT_PAGE.replace("__EMAIL__", html.escape(email.group(0)))
                                      .replace("__TOKEN__", html.escape(token.group(1))))
    (out / "robots.txt").write_text("User-agent: *\nAllow: /bot\nAllow: /bot.html\nDisallow: /\n")
    (out / "_headers").write_text("/*\n  X-Robots-Tag: noindex, nofollow\n  X-Content-Type-Options: nosniff\n  Referrer-Policy: no-referrer\n")
    return {"vendors": len(vendors), "path": str(out)}
