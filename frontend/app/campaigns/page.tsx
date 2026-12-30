"use client";
import { useCallback, useEffect, useState } from "react";

const API=process.env.NEXT_PUBLIC_API_BASE_URL||"http://localhost:8000";
type Campaign={campaign_id:string;name:string;channel:string;status:string;scheduled_at?:string};
type Segment={segment_id:string;name:string;definition:unknown};
type Preview={recipient_count:number;recipients:{contact_id:string;name?:string;email?:string;phone?:string}[];dispatch_ready:boolean;notice:string};
type DeliveryReport={campaign_id:string;campaign_name:string;channel:string;campaign_status:string;total_recipients:number;pending:number;attempts:number;counts:Record<string,number>;delivered_rate:number;completion_rate:number;generated_at:string;notice:string};
export default function CampaignsPage(){
 const [token,setToken]=useState("");
 const [items,setItems]=useState<Campaign[]>([]);
 const [segments,setSegments]=useState<Segment[]>([]);
 const [segmentName,setSegmentName]=useState("");
 const [segmentField,setSegmentField]=useState("tags");
 const [segmentValue,setSegmentValue]=useState("");
 const [segmentId,setSegmentId]=useState("");
 const [name,setName]=useState("");
 const [channel,setChannel]=useState("whatsapp");
 const [contactIds,setContactIds]=useState("");
 const [message,setMessage]=useState("");
 const [selected,setSelected]=useState<Campaign|null>(null);
 const [preview,setPreview]=useState<Preview|null>(null);\n const [report,setReport]=useState<DeliveryReport|null>(null);
 const [scheduleAt,setScheduleAt]=useState("");
 const [notice,setNotice]=useState("");
 const [busy,setBusy]=useState(false);
 const headers=useCallback(()=>({"Content-Type":"application/json",...(token?{Authorization:"Bearer "+token}:{})}),[token]);
 const call=useCallback(async(path:string,options:RequestInit={})=>{const r=await fetch(API+path,{...options,headers:{...headers(),...options.headers}});const d=await r.json().catch(()=>({}));if(!r.ok)throw new Error(d.detail||"Request failed ("+r.status+")");return d;},[headers]);
 const load=useCallback(async()=>{const [d,s]=await Promise.all([call("/v1/campaigns?limit=100"),call("/v1/segments?limit=100")]);setItems(d.items||[]);setSegments(s.items||[]);},[call]);
 useEffect(()=>{setToken(localStorage.getItem("vytron_token")||"");},[]);
 useEffect(()=>{if(token)load().catch(e=>setNotice(e.message));},[token,load]);
 async function create(e:React.FormEvent){e.preventDefault();setBusy(true);setNotice("");try{const ids=contactIds.split(/[\s,]+/).filter(Boolean);const audience=segmentId?{segment_id:segmentId}:{contact_ids:ids};const d=await call("/v1/campaigns",{method:"POST",body:JSON.stringify({name,channel,audience,content:{type:"text",body:message}})});setName("");setMessage("");setSelected({campaign_id:d.campaign_id,name,channel,status:"draft"});await load();setNotice("Draft saved. Preview the recipients before scheduling.");}catch(e){setNotice(e instanceof Error?e.message:"Could not create campaign.");}finally{setBusy(false);}}
 async function createSegment(e:React.FormEvent){e.preventDefault();setBusy(true);try{const definition={match:"all",conditions:[{field:segmentField,op:segmentField==="tags"?"contains":"eq",value:segmentValue}]};const d=await call("/v1/segments",{method:"POST",body:JSON.stringify({name:segmentName,...definition})});setSegmentName("");setSegmentValue("");setSegmentId(d.segment_id);await load();setNotice("Dynamic audience segment saved.");}catch(e){setNotice(e instanceof Error?e.message:"Could not save segment.");}finally{setBusy(false);}}
 async function loadReport(c:Campaign){setBusy(true);setSelected(c);setNotice("");try{setReport(await call("/v1/campaigns/"+c.campaign_id+"/report"));}catch(e){setNotice(e instanceof Error?e.message:"Could not load delivery report.");}finally{setBusy(false);}}\n async function doPreview(c:Campaign){setBusy(true);setSelected(c);setNotice("");try{setPreview(await call("/v1/campaigns/"+c.campaign_id+"/preview",{method:"POST",body:"{}"}));}catch(e){setNotice(e instanceof Error?e.message:"Preview failed.");}finally{setBusy(false);}}
 async function schedule(){if(!selected||!scheduleAt)return;setBusy(true);try{await call("/v1/campaigns/"+selected.campaign_id+"/schedule",{method:"POST",body:JSON.stringify({scheduled_at:new Date(scheduleAt).toISOString()})});setNotice("Campaign scheduled in VYTRON. No messages are dispatched until the provider worker is enabled.");setPreview(null);await load();}catch(e){setNotice(e instanceof Error?e.message:"Could not schedule campaign.");}finally{setBusy(false);}}
 async function pause(c:Campaign){setBusy(true);try{await call("/v1/campaigns/"+c.campaign_id+"/pause",{method:"POST",body:"{}"});setNotice("Campaign paused.");await load();}catch(e){setNotice(e instanceof Error?e.message:"Could not pause campaign.");}finally{setBusy(false);}}
 async function resume(c:Campaign){setBusy(true);try{await call("/v1/campaigns/"+c.campaign_id+"/resume",{method:"POST",body:"{}"});setNotice("Campaign schedule resumed. Dispatch remains disabled until providers are configured.");await load();}catch(e){setNotice(e instanceof Error?e.message:"Could not resume campaign.");}finally{setBusy(false);}}
 return <main className="campaign-page">
  <header className="campaign-header"><div><p className="campaign-eyebrow">MULTI-CHANNEL ENGAGEMENT</p><h1>Campaign Studio</h1><p>Create drafts, preview audiences and schedule campaigns.</p></div></header>
  {notice&&<div className="campaign-notice" role="status">{notice}</div>}
  {!token&&<p>Sign in to manage campaigns.</p>}
  <div className="campaign-layout">
   <section className="campaign-panel"><h2>Dynamic audience segments</h2><p>Build reusable audiences from contact status or tags. Channel consent is checked separately in every campaign preview.</p><form className="campaign-form" onSubmit={createSegment}><label>Segment name<input required minLength={2} value={segmentName} onChange={e=>setSegmentName(e.target.value)} placeholder="Active VIP customers"/></label><label>Filter field<select value={segmentField} onChange={e=>setSegmentField(e.target.value)}><option value="tags">Contact tag</option><option value="status">Contact status</option><option value="email">Email address</option><option value="phone">Phone number</option></select></label><label>Match value<input required value={segmentValue} onChange={e=>setSegmentValue(e.target.value)} placeholder="vip or active"/></label><button disabled={busy||!token} type="submit">Save segment</button></form>{segments.length>0&&<p>{segments.length} saved segment(s) available.</p>}</section>
   <section className="campaign-panel"><h2>Create campaign</h2><form onSubmit={create} className="campaign-form">
    <label>Campaign name<input required minLength={2} value={name} onChange={e=>setName(e.target.value)} placeholder="Product launch follow-up"/></label>
    <label>Channel<select value={channel} onChange={e=>setChannel(e.target.value)}><option value="whatsapp">WhatsApp</option><option value="telegram">Telegram</option><option value="email">Email</option><option value="sms">SMS</option></select></label>
    <label>Saved audience segment<select value={segmentId} onChange={e=>setSegmentId(e.target.value)}><option value="">Use explicit contact IDs instead</option>{segments.map(s=><option key={s.segment_id} value={s.segment_id}>{s.name}</option>)}</select></label>
    {!segmentId&&<label>Contact IDs (comma or space separated)<textarea value={contactIds} onChange={e=>setContactIds(e.target.value)} rows={3} placeholder="Paste contact UUIDs"/></label>}
    <label>Message content<textarea required value={message} onChange={e=>setMessage(e.target.value)} rows={5} placeholder="Write your campaign content…"/></label>
    <button disabled={busy||!token} type="submit">Save draft</button>
   </form></section>
   <section className="campaign-panel"><div className="campaign-list-head"><h2>Campaigns</h2><span>{items.length}</span></div>
    {items.length===0?<p>No campaigns yet.</p>:items.map(c=><article className="campaign-record" key={c.campaign_id}><div><strong>{c.name}</strong><span>{c.channel} · {c.status}{c.scheduled_at?" · "+new Date(c.scheduled_at).toLocaleString():""}</span></div><div className="campaign-actions"><button onClick={()=>void doPreview(c)} disabled={busy}>Preview</button><button onClick={()=>void loadReport(c)} disabled={busy}>Report</button>{c.status==="scheduled"&&<button onClick={()=>void pause(c)} disabled={busy}>Pause</button>}{c.status==="paused"&&<button onClick={()=>void resume(c)} disabled={busy}>Resume</button>}</div></article>)}
   </section>
  </div>
  {report&&selected&&report.campaign_id===selected.campaign_id&&<section className="campaign-panel campaign-preview"><h2>Delivery report · {report.campaign_name}</h2><p>{report.channel} · {report.campaign_status} · {report.total_recipients} recipients · {report.attempts} attempts</p><div className="campaign-report-grid">{Object.entries(report.counts).map(([status,count])=><div className="campaign-report-stat" key={status}><strong>{count}</strong><span>{status}</span></div>)}</div><p><b>Delivered rate:</b> {(report.delivered_rate*100).toFixed(1)}% · <b>Completion:</b> {(report.completion_rate*100).toFixed(1)}%</p><p className="campaign-warning">{report.notice}</p><small>Generated {new Date(report.generated_at).toLocaleString()}</small></section>}
  {preview&&selected&&<section className="campaign-panel campaign-preview"><h2>Audience preview · {selected.name}</h2><p><b>{preview.recipient_count}</b> matching contacts · {selected.channel}</p><div className="campaign-recipient-list">{preview.recipients.map(x=><div key={x.contact_id}><strong>{x.name||"Unnamed contact"}</strong><span>{x.email||x.phone||x.contact_id}</span></div>)}</div><p className="campaign-warning">{preview.notice}</p><label>Schedule time<input type="datetime-local" value={scheduleAt} onChange={e=>setScheduleAt(e.target.value)}/></label><button disabled={busy||!scheduleAt} onClick={()=>void schedule()}>Schedule campaign</button></section>}
 </main>;
}
