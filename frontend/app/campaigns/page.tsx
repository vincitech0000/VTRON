"use client";
import { useCallback, useEffect, useState } from "react";

const API=process.env.NEXT_PUBLIC_API_BASE_URL||"http://localhost:8000";
type Campaign={campaign_id:string;name:string;channel:string;status:string;scheduled_at?:string};
type Preview={recipient_count:number;recipients:{contact_id:string;name?:string;email?:string;phone?:string}[];dispatch_ready:boolean;notice:string};
export default function CampaignsPage(){
 const [token,setToken]=useState("");
 const [items,setItems]=useState<Campaign[]>([]);
 const [name,setName]=useState("");
 const [channel,setChannel]=useState("whatsapp");
 const [contactIds,setContactIds]=useState("");
 const [message,setMessage]=useState("");
 const [selected,setSelected]=useState<Campaign|null>(null);
 const [preview,setPreview]=useState<Preview|null>(null);
 const [scheduleAt,setScheduleAt]=useState("");
 const [notice,setNotice]=useState("");
 const [busy,setBusy]=useState(false);
 const headers=useCallback(()=>({"Content-Type":"application/json",...(token?{Authorization:"Bearer "+token}:{})}),[token]);
 const call=useCallback(async(path:string,options:RequestInit={})=>{const r=await fetch(API+path,{...options,headers:{...headers(),...options.headers}});const d=await r.json().catch(()=>({}));if(!r.ok)throw new Error(d.detail||"Request failed ("+r.status+")");return d;},[headers]);
 const load=useCallback(async()=>{const d=await call("/v1/campaigns?limit=100");setItems(d.items||[]);},[call]);
 useEffect(()=>{setToken(localStorage.getItem("vytron_token")||"");},[]);
 useEffect(()=>{if(token)load().catch(e=>setNotice(e.message));},[token,load]);
 async function create(e:React.FormEvent){e.preventDefault();setBusy(true);setNotice("");try{const ids=contactIds.split(/[\s,]+/).filter(Boolean);const d=await call("/v1/campaigns",{method:"POST",body:JSON.stringify({name,channel,audience:{contact_ids:ids},content:{type:"text",body:message}})});setName("");setMessage("");setSelected({campaign_id:d.campaign_id,name,channel,status:"draft"});await load();setNotice("Draft saved. Preview the recipients before scheduling.");}catch(e){setNotice(e instanceof Error?e.message:"Could not create campaign.");}finally{setBusy(false);}}
 async function doPreview(c:Campaign){setBusy(true);setSelected(c);setNotice("");try{setPreview(await call("/v1/campaigns/"+c.campaign_id+"/preview",{method:"POST",body:"{}"}));}catch(e){setNotice(e instanceof Error?e.message:"Preview failed.");}finally{setBusy(false);}}
 async function schedule(){if(!selected||!scheduleAt)return;setBusy(true);try{await call("/v1/campaigns/"+selected.campaign_id+"/schedule",{method:"POST",body:JSON.stringify({scheduled_at:new Date(scheduleAt).toISOString()})});setNotice("Campaign scheduled in VYTRON. No messages are dispatched until the provider worker is enabled.");setPreview(null);await load();}catch(e){setNotice(e instanceof Error?e.message:"Could not schedule campaign.");}finally{setBusy(false);}}
 async function pause(c:Campaign){setBusy(true);try{await call("/v1/campaigns/"+c.campaign_id+"/pause",{method:"POST",body:"{}"});setNotice("Campaign paused.");await load();}catch(e){setNotice(e instanceof Error?e.message:"Could not pause campaign.");}finally{setBusy(false);}}\n async function resume(c:Campaign){setBusy(true);try{await call("/v1/campaigns/"+c.campaign_id+"/resume",{method:"POST",body:"{}"});setNotice("Campaign schedule resumed. Dispatch remains disabled until providers are configured.");await load();}catch(e){setNotice(e instanceof Error?e.message:"Could not resume campaign.");}finally{setBusy(false);}}
 return <main className="campaign-page">
  <header className="campaign-header"><div><p className="campaign-eyebrow">MULTI-CHANNEL ENGAGEMENT</p><h1>Campaign Studio</h1><p>Create drafts, preview audiences and schedule campaigns.</p></div></header>
  {notice&&<div className="campaign-notice" role="status">{notice}</div>}
  {!token&&<p>Sign in to manage campaigns.</p>}
  <div className="campaign-layout">
   <section className="campaign-panel"><h2>Create campaign</h2><form onSubmit={create} className="campaign-form">
    <label>Campaign name<input required minLength={2} value={name} onChange={e=>setName(e.target.value)} placeholder="Product launch follow-up"/></label>
    <label>Channel<select value={channel} onChange={e=>setChannel(e.target.value)}><option value="whatsapp">WhatsApp</option><option value="telegram">Telegram</option><option value="email">Email</option><option value="sms">SMS</option></select></label>
    <label>Contact IDs (comma or space separated)<textarea value={contactIds} onChange={e=>setContactIds(e.target.value)} rows={3} placeholder="Paste contact UUIDs. Audience segments will be added in a later phase."/></label>
    <label>Message content<textarea required value={message} onChange={e=>setMessage(e.target.value)} rows={5} placeholder="Write your campaign content…"/></label>
    <button disabled={busy||!token} type="submit">Save draft</button>
   </form></section>
   <section className="campaign-panel"><div className="campaign-list-head"><h2>Campaigns</h2><span>{items.length}</span></div>
    {items.length===0?<p>No campaigns yet.</p>:items.map(c=><article className="campaign-record" key={c.campaign_id}><div><strong>{c.name}</strong><span>{c.channel} · {c.status}{c.scheduled_at?" · "+new Date(c.scheduled_at).toLocaleString():""}</span></div><div className="campaign-actions"><button onClick={()=>void doPreview(c)} disabled={busy}>Preview</button>{c.status==="scheduled"&&<button onClick={()=>void pause(c)} disabled={busy}>Pause</button>}{c.status==="paused"&&<button onClick={()=>void resume(c)} disabled={busy}>Resume</button>}</div></article>)}
   </section>
  </div>
  {preview&&selected&&<section className="campaign-panel campaign-preview"><h2>Audience preview · {selected.name}</h2><p><b>{preview.recipient_count}</b> matching contacts · {selected.channel}</p><div className="campaign-recipient-list">{preview.recipients.map(x=><div key={x.contact_id}><strong>{x.name||"Unnamed contact"}</strong><span>{x.email||x.phone||x.contact_id}</span></div>)}</div><p className="campaign-warning">{preview.notice}</p><label>Schedule time<input type="datetime-local" value={scheduleAt} onChange={e=>setScheduleAt(e.target.value)}/></label><button disabled={busy||!scheduleAt} onClick={()=>void schedule()}>Schedule campaign</button></section>}
 </main>;
}
