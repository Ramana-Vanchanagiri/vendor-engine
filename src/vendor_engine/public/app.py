"""Public, read-only demo: filter vendors by locality / category and download name, phone and address.

Deliberately tiny and separate from the keyed REST API: no write routes, no API keys, no admin data. Shows only
vendors that are active (not merged, removed or awaiting a terms review) and only phones above a minimum confidence.
"""
import csv
import html
import hmac
import io
import re
import time
from collections import defaultdict, deque
from typing import Callable, Iterator

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import HTMLResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from vendor_engine.export.exporter import _category_ids
from vendor_engine.settings import settings
from vendor_engine.storage.db import SessionLocal
from vendor_engine.storage.models import Category, Vendor, VendorAddress, VendorCategory, VendorContact

MIN_PHONE_CONFIDENCE = 0.4     # hides low-confidence numbers (e.g. another city's landline)
MAX_PHONES = 3


def get_session() -> Iterator[Session]:
    s = SessionLocal()
    try:
        yield s
    finally:
        s.close()


def _visible(q):
    q = q.where(Vendor.status == "active", Vendor.removed_at.is_(None), Vendor.merged_into_id.is_(None),
                Vendor.canonical_name.is_not(None), Vendor.city.in_(("Hyderabad", "Secunderabad")))
    if settings.demo_require_complete:   # a half-empty row looks broken; incomplete vendors stay in the database
        q = q.where(
            Vendor.id.in_(select(VendorContact.vendor_id).where(
                VendorContact.kind == "phone", VendorContact.confidence >= MIN_PHONE_CONFIDENCE)),
            Vendor.id.in_(select(VendorAddress.vendor_id)))
    return q


def _find(session: Session, locality: list[str] | None, category: list[str] | None, text: str | None, limit: int,
          with_slugs: bool = False) -> list[dict]:
    q = _visible(select(Vendor))
    if locality:   # several areas = any of them
        q = q.where(func.lower(Vendor.locality).in_([x.lower() for x in locality[:50]]))
    if category:   # several categories = any of them (a category includes its sub-categories)
        ids: set[int] = set()
        for slug in category[:30]:
            ids |= _category_ids(session, slug)
        q = q.where(Vendor.id.in_(select(VendorCategory.vendor_id).where(VendorCategory.category_id.in_(ids))))
    if text:
        pat = "%" + text.strip().lower().replace("%", "").replace("_", "") + "%"   # name OR what they supply
        q = q.where(or_(Vendor.name_normalized.ilike(pat), Vendor.id.in_(
            select(VendorCategory.vendor_id).join(Category, Category.id == VendorCategory.category_id)
            .where(or_(func.lower(Category.name).like(pat), Category.slug.like(pat))))))
    vendors = session.scalars(q.order_by(Vendor.canonical_name).limit(limit)).all()
    ids = [v.id for v in vendors]
    phones: dict[int, list[str]] = defaultdict(list)
    for vid, val in session.execute(select(VendorContact.vendor_id, VendorContact.value_normalized).where(
            VendorContact.vendor_id.in_(ids), VendorContact.kind == "phone",
            VendorContact.confidence >= MIN_PHONE_CONFIDENCE).order_by(VendorContact.confidence.desc(), VendorContact.id)):
        if len(phones[vid]) < MAX_PHONES:
            phones[vid].append(val)
    addr: dict[int, str] = {}
    for vid, a in session.execute(select(VendorAddress.vendor_id, VendorAddress.normalized).where(
            VendorAddress.vendor_id.in_(ids)).order_by(VendorAddress.id)):
        addr.setdefault(vid, a)
    cats: dict[int, list[str]] = defaultdict(list)
    slugs: dict[int, list[str]] = defaultdict(list)
    for vid, name, slug in session.execute(select(VendorCategory.vendor_id, Category.name, Category.slug).join(
            Category, Category.id == VendorCategory.category_id).where(VendorCategory.vendor_id.in_(ids))
            .order_by(VendorCategory.confidence.desc())):
        cats[vid].append(name)
        slugs[vid].append(slug)
    rows = [{"name": v.canonical_name, "phones": phones.get(v.id, []), "address": addr.get(v.id),
             "locality": v.locality, "categories": cats.get(v.id, [])} for v in vendors]
    if with_slugs:   # used only by the static export's own filtering; never returned by the API
        for r, v in zip(rows, vendors):
            r["category_slugs"] = slugs.get(v.id, [])
    return rows


def filter_options(session: Session) -> dict:
    """Options that can actually return something, each with its vendor count."""
    vis = _visible(select(Vendor.id)).subquery()
    locs = session.execute(select(Vendor.locality, func.count()).where(
        Vendor.id.in_(select(vis.c.id)), Vendor.locality.is_not(None)).group_by(Vendor.locality)
        .order_by(Vendor.locality)).all()
    cats = session.execute(select(Category.slug, Category.name, func.count(VendorCategory.vendor_id.distinct()))
                           .join(VendorCategory, VendorCategory.category_id == Category.id)
                           .where(VendorCategory.vendor_id.in_(select(vis.c.id)))
                           .group_by(Category.slug, Category.name).order_by(Category.name)).all()
    return {"total": session.scalar(select(func.count()).select_from(vis)),
            "localities": [{"name": n, "count": c} for n, c in locs],
            "categories": [{"slug": s, "name": n, "count": c} for s, n, c in cats]}


def _safe_cell(v: str | None) -> str:
    """Stop spreadsheet formula injection: a cell that starts with = + - @ is prefixed with a quote."""
    v = v or ""
    if re.fullmatch(r"\+?\d[\d ]*(?:; \+?\d[\d ]*)*", v):  # phone numbers keep their leading +
        return v
    return "'" + v if v and v[0] in "=+-@\t\r" else v


def create_app(session_dep: Callable = get_session, password: str | None = None) -> FastAPI:
    password = settings.demo_password if password is None else password
    app = FastAPI(title="Vendor directory demo", docs_url=None, redoc_url=None, openapi_url=None)
    basic = HTTPBasic(auto_error=False)
    hits: dict[str, deque] = defaultdict(deque)

    def guard(request: Request, creds: HTTPBasicCredentials | None = Depends(basic)) -> None:
        now = time.monotonic()
        q = hits[request.client.host if request.client else "?"]
        while q and now - q[0] > 60:
            q.popleft()
        if len(q) >= settings.demo_requests_per_minute:
            raise HTTPException(429, "Too many requests, please slow down.")
        q.append(now)
        if password and not (creds and hmac.compare_digest(creds.password.encode(), password.encode())):
            raise HTTPException(401, "Password required", headers={"WWW-Authenticate": 'Basic realm="demo"'})

    @app.get("/health")
    def health() -> dict:
        return {"ok": True}

    @app.get("/", response_class=HTMLResponse, dependencies=[Depends(guard)])
    def page() -> str:
        return (PAGE.replace("__NAME__", html.escape(settings.demo_name))
                .replace("__TAGLINE__", html.escape(settings.demo_tagline)))

    @app.get("/api/filters", dependencies=[Depends(guard)])
    def filters(session: Session = Depends(session_dep)) -> dict:
        return filter_options(session)

    @app.get("/api/vendors", dependencies=[Depends(guard)])
    def vendors(locality: list[str] | None = Query(None), category: list[str] | None = Query(None), all: bool = False, q: str | None = Query(None, max_length=80),
                session: Session = Depends(session_dep)) -> dict:
        if not (all or locality or category or (q and q.strip())):   # first visit: nothing until Search is pressed
            return {"results": [], "truncated": False, "limit": settings.demo_max_rows, "needs_filter": True}
        rows = _find(session, locality, category, q, settings.demo_max_rows + 1)
        return {"results": rows[:settings.demo_max_rows], "truncated": len(rows) > settings.demo_max_rows,
                "limit": settings.demo_max_rows}

    @app.get("/api/vendors.csv", dependencies=[Depends(guard)])
    def vendors_csv(locality: list[str] | None = Query(None), category: list[str] | None = Query(None), all: bool = False,
                    q: str | None = Query(None, max_length=80), session: Session = Depends(session_dep)) -> Response:
        if not (all or locality or category or (q and q.strip())):
            raise HTTPException(400, "Press Search first, or choose an area, category or search word.")
        rows = _find(session, locality, category, q, settings.demo_csv_max_rows)
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["Name", "Phone", "Address", "Locality", "Category"])
        for r in rows:
            w.writerow([_safe_cell(r["name"]), _safe_cell("; ".join(r["phones"])), _safe_cell(r["address"]),
                        _safe_cell(r["locality"]), _safe_cell("; ".join(r["categories"]))])
        return Response("﻿" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="vendors.csv"'})

    return app


PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>__NAME__ — Hyderabad interior vendors</title>
<style>
:root{--ink:#17202e;--mut:#5d6b82;--line:#e1e6ef;--bg:#f3f5f9;--brand:#1f4fd8;--brand-d:#183fae;--navy:#0f2347}
*{box-sizing:border-box} body{font:15px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;margin:0;background:var(--bg);color:var(--ink)}
header{background:linear-gradient(135deg,var(--navy),#1b3a7a);color:#fff;padding:34px 16px 64px}
.wrap{max-width:1040px;margin:0 auto} h1{margin:0 0 6px;font-size:27px;letter-spacing:-.3px;font-weight:650;max-width:760px} .brand{font-size:13px;font-weight:700;letter-spacing:2.2px;text-transform:uppercase;color:#8fb0ff;margin-bottom:10px}
header p{margin:0;color:#c9d5ee;max-width:640px}
.stats{display:flex;gap:22px;margin-top:18px;flex-wrap:wrap;color:#dbe5fb;font-size:14px} .stats b{color:#fff;font-size:20px;display:block}
main{max-width:1040px;margin:-40px auto 40px;padding:0 16px}
.card{background:#fff;border:1px solid var(--line);border-radius:12px;box-shadow:0 2px 10px rgba(15,35,71,.06)}
.filters{padding:16px;display:grid;grid-template-columns:1fr 1fr 1.3fr auto;gap:10px;align-items:end}
@media(max-width:820px){.filters{grid-template-columns:1fr 1fr}.filters .wide{grid-column:1/-1}}
label.l{display:block;font-size:12px;font-weight:600;color:var(--mut);margin-bottom:4px;text-transform:uppercase;letter-spacing:.4px}
.dd{position:relative} .dd>summary,input.t{width:100%;padding:10px 12px;border:1px solid #c7cfdd;border-radius:8px;background:#fff;font:inherit;list-style:none;cursor:pointer;min-height:42px;display:flex;justify-content:space-between;align-items:center}
.dd>summary::after{content:"\\25BE";color:var(--mut)} .dd>summary::-webkit-details-marker{display:none}
input.t{cursor:text} input.t:focus,.dd[open]>summary{outline:2px solid #b9c9f7;border-color:var(--brand)}
.opts{position:absolute;z-index:10;left:0;right:0;min-width:240px;background:#fff;border:1px solid var(--line);border-radius:10px;box-shadow:0 8px 24px rgba(15,35,71,.16);max-height:300px;overflow:auto;padding:6px;margin-top:4px}
.opts label{display:flex;gap:8px;align-items:center;padding:6px 8px;border-radius:6px;cursor:pointer} .opts label:hover{background:#f0f4ff}
.opts .n{margin-left:auto;color:var(--mut);font-size:12px}
button{font:inherit;border-radius:8px;padding:10px 16px;cursor:pointer;min-height:42px;border:1px solid var(--brand);background:var(--brand);color:#fff;font-weight:600}
button:hover{background:var(--brand-d)} button.ghost{background:#fff;color:var(--brand)} button.ghost:hover{background:#f0f4ff} button:disabled{opacity:.45;cursor:not-allowed}
.chips{display:flex;flex-wrap:wrap;gap:6px;padding:0 16px 14px;align-items:center}
.chip{background:#e8eefc;color:#27458f;border-radius:999px;padding:3px 6px 3px 12px;font-size:13px;display:inline-flex;gap:4px;align-items:center}
.chip button{all:unset;cursor:pointer;padding:0 6px;font-size:16px;line-height:1;color:#27458f} .link{background:none;border:0;color:var(--brand);padding:2px 6px;min-height:0;font-weight:500}
.bar{display:flex;justify-content:space-between;align-items:center;margin:22px 4px 10px;gap:10px;flex-wrap:wrap} .bar h2{margin:0;font-size:17px}
table{width:100%;border-collapse:collapse} th{background:#f6f8fc;text-align:left;font-size:12px;text-transform:uppercase;letter-spacing:.4px;color:var(--mut);padding:10px 14px;border-bottom:1px solid var(--line)}
td{padding:13px 14px;border-bottom:1px solid #eef1f6;vertical-align:top} tbody tr:last-child td{border-bottom:0} tbody tr:hover{background:#f8faff}
td.nm{font-weight:600} .pill{display:inline-block;background:#eef2fb;color:#3a4d7a;border-radius:999px;padding:1px 9px;margin:4px 4px 0 0;font-size:12px;font-weight:500}
td a{color:var(--brand);text-decoration:none;white-space:nowrap;display:block} td a:hover{text-decoration:underline}
@media(max-width:700px){th:nth-child(3),td:nth-child(3){display:none} .mob{display:block!important} td{padding:12px 10px} header{padding-bottom:56px} h1{font-size:22px}}
.mob{display:none;font-weight:400;color:var(--mut);font-size:13px;margin-top:3px}
.empty{text-align:center;padding:46px 20px;color:var(--mut)} .empty h3{color:var(--ink);margin:0 0 6px;font-size:18px} .empty .q{display:flex;gap:8px;justify-content:center;flex-wrap:wrap;margin-top:16px}
.q button{background:#fff;color:var(--brand);border-color:#c7d3f5;font-weight:500;padding:7px 14px;min-height:0} .q button:hover{background:#f0f4ff}
footer{color:var(--mut);font-size:13px;padding:6px 4px} .note{font-size:12.5px;color:var(--mut);margin-top:14px}
</style></head><body>
<header><div class="wrap"><div class="brand">__NAME__</div><h1>__TAGLINE__</h1>
<p>Find plywood, laminate, hardware, glass and other interior suppliers. Pick an area or a category to begin.</p>
<div class="stats" id="stats"></div></div></header>
<main>
<div class="card"><div class="filters">
 <div><label class="l">Area</label><details class="dd" id="locality"><summary>All areas</summary><div class="opts"></div></details></div>
 <div><label class="l">Category</label><details class="dd" id="category"><summary>All categories</summary><div class="opts"></div></details></div>
 <div class="wide"><label class="l" for="q">Name or product</label><input class="t" id="q" placeholder="e.g. veneer, kitchen, Gupta" maxlength="80"></div>
 <button id="go">Search</button>
</div><div class="chips" id="chips"></div></div>
<div class="bar"><h2 id="title">Results</h2><button id="csv" class="ghost" disabled>Download CSV</button></div>
<div class="card" id="results"></div>
<p class="note">Details come from each business's own public website and have not been independently verified. Found a mistake, or want a business removed? Contact the site owner.</p>
</main><script>
const $=id=>document.getElementById(id);
const state={locality:new Set(),category:new Set(),all:false};let meta={localities:[],categories:[]};
const catName=s=>(meta.categories.find(c=>c.slug==s)||{}).name||s;
function qs(){const p=new URLSearchParams();state.locality.forEach(v=>p.append('locality',v));state.category.forEach(v=>p.append('category',v));const t=$('q').value.trim();if(t)p.set('q',t);if(state.all&&!p.toString())p.set('all','1');return p}
const hasFilter=()=>state.all||state.locality.size||state.category.size||$('q').value.trim();
function el(tag,cls,text){const e=document.createElement(tag);if(cls)e.className=cls;if(text!=null)e.textContent=text;return e}
function summary(id,all){const n=state[id].size;document.querySelector('#'+id+' summary').textContent=n?n+' selected':all}
function addOpt(id,value,text,count){const l=el('label'),i=el('input');i.type='checkbox';i.value=value;i.checked=state[id].has(value);
  i.onchange=()=>{i.checked?state[id].add(value):state[id].delete(value);sync()};l.append(i,el('span',null,text),el('span','n',count));document.querySelector('#'+id+' .opts').appendChild(l)}
function chips(){const box=$('chips');box.replaceChildren();const add=(set,id,label)=>set.forEach(v=>{const c=el('span','chip',label(v));const x=el('button',null,'×');x.title='Remove';x.onclick=()=>{state[id].delete(v);document.querySelectorAll('#'+id+' input').forEach(i=>{if(i.value==v)i.checked=false});sync()};c.appendChild(x);box.appendChild(c)});
  add(state.locality,'locality',v=>v);add(state.category,'category',catName);
  if(state.all&&!state.locality.size&&!state.category.size&&!$('q').value.trim()){const c=el('span','chip','All vendors'),x=el('button',null,'\u00d7');x.title='Remove';x.onclick=()=>{state.all=false;sync()};c.appendChild(x);box.appendChild(c)}
  if(state.locality.size+state.category.size>1||(hasFilter()&&state.locality.size+state.category.size)){const b=el('button','link','Clear all');b.onclick=()=>{state.all=false;state.locality.clear();state.category.clear();$('q').value='';document.querySelectorAll('.opts input').forEach(i=>i.checked=false);sync()};box.appendChild(b)}
  box.style.display=box.children.length?'flex':'none'}
function sync(){summary('locality','All areas');summary('category','All categories');chips();load()}
function quick(label,fn){const b=el('button',null,label);b.onclick=fn;return b}
function showEmpty(kind){const r=$('results');r.replaceChildren();const d=el('div','empty');
  if(kind=='start'){d.append(el('h3',null,'Choose what you are looking for'),el('div',null,'Pick an area or a category above, or try one of these.'));
    const q=el('div','q');meta.categories.slice().sort((a,b)=>b.count-a.count).slice(0,4).forEach(c=>q.append(quick(c.name,()=>{state.category.add(c.slug);document.querySelectorAll('#category input').forEach(i=>{if(i.value==c.slug)i.checked=true});sync()})));
    meta.localities.slice().sort((a,b)=>b.count-a.count).slice(0,3).forEach(l=>q.append(quick(l.name,()=>{state.locality.add(l.name);document.querySelectorAll('#locality input').forEach(i=>{if(i.value==l.name)i.checked=true});sync()})));d.append(q)}
  else d.append(el('h3',null,'No vendors match these filters'),el('div',null,'Remove a filter above or try a different word. More vendors are added regularly.'));
  r.appendChild(d)}
async function load(){
  if(!hasFilter()){$('title').textContent='Results';$('csv').disabled=true;showEmpty('start');return}
  $('title').textContent='Searching\u2026';
  const r=await fetch('/api/vendors?'+qs());if(!r.ok){$('title').textContent='Could not load. Please try again.';return}
  const d=await r.json();$('csv').disabled=!d.results.length;
  $('title').textContent=d.results.length+' vendor'+(d.results.length==1?'':'s')+(d.truncated?' (first '+d.limit+' shown)':'');
  if(!d.results.length){showEmpty('none');return}
  const t=el('table'),h=el('thead'),hr=el('tr');['Business','Phone','Address'].forEach(x=>hr.appendChild(el('th',null,x)));h.appendChild(hr);t.appendChild(h);const b=el('tbody');
  d.results.forEach(v=>{const tr=el('tr'),n=el('td','nm',v.name);if(v.address)n.appendChild(el('div','mob',v.address));v.categories.slice(0,3).forEach(c=>n.appendChild(el('div','pill',c)));
    const p=el('td');v.phones.forEach(x=>{const a=el('a',null,x);a.href='tel:'+x;p.appendChild(a)});if(!v.phones.length)p.textContent='—';
    tr.append(n,p,el('td',null,v.address||'—'));b.appendChild(tr)});
  t.appendChild(b);$('results').replaceChildren(t)}
async function init(){
  const f=await (await fetch('/api/filters')).json();meta=f;
  const s=$('stats');[[f.total,'vendors listed'],[f.localities.length,'areas'],[f.categories.length,'categories']].forEach(([n,l])=>{const d=el('div');d.append(el('b',null,n),l);s.appendChild(d)});
  f.localities.forEach(l=>addOpt('locality',l.name,l.name,l.count));f.categories.forEach(c=>addOpt('category',c.slug,c.name,c.count));
  document.addEventListener('click',e=>document.querySelectorAll('details.dd[open]').forEach(d=>{if(!d.contains(e.target))d.open=false}));
  sync()}
const search=()=>{if(!state.locality.size&&!state.category.size&&!$('q').value.trim())state.all=true;chips();load()};
$('go').onclick=search;$('q').onkeydown=e=>{if(e.key==='Enter')search()};
$('csv').onclick=()=>{window.downloadCsv?window.downloadCsv(qs()):location.href='/api/vendors.csv?'+qs()};
init();
</script></body></html>"""
