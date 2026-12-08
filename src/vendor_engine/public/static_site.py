"""Static snapshot of the demo: index.html + data.json, hostable on any static host (Netlify, GitHub Pages...).

Filtering and the CSV download run in the visitor's browser. No server, no database and no Google calls are involved,
so nothing can be abused to spend budget. Only the same fields as the live demo are exported (name, phone, address,
area, categories). The page is marked noindex so search engines don't list it.
"""
import json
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
    (out / "robots.txt").write_text("User-agent: *\nDisallow: /\n")
    (out / "_headers").write_text("/*\n  X-Robots-Tag: noindex, nofollow\n  X-Content-Type-Options: nosniff\n  Referrer-Policy: no-referrer\n")
    return {"vendors": len(vendors), "path": str(out)}
