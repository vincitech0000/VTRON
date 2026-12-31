"use client";
import { apiFetch } from "../../../lib/api";
import Link from "next/link";
import { useEffect, useState } from "react";
import { useParams } from "next/navigation";

type Row={ [key:string]:any };
type Profile={contact:Row;deals:Row[];tasks:Row[];conversations:Row[];activity:Row[];activity_next_cursor?:string|null};
type Consent={channel:string;consent_status:string;source?:string};
function date(v?:string){if(!v)return "—";const d=new Date(v);return Number.isNaN(d.getTime())?"—":d.toLocaleString();}
export default function Customer360Page(){
  const params=useParams<{contactId:string}>();
  const [data,setData]=useState<Profile|null>(null);
  const [consents,setConsents]=useState<Consent[]>([]);
  const [consentBusy,setConsentBusy]=useState(false);
  const [error,setError]=useState("");
  const [loading,setLoading]=useState(true);
  const [aiSummary,setAiSummary]=useState("");
  const [aiBusy,setAiBusy]=useState(false);
  const [maskSummaryPII,setMaskSummaryPII]=useState(true);
  const [aiModelName,setAiModelName]=useState("");
  useEffect(()=>{
    const token=localStorage.getItem("vytron_token");
    if(!token){setError("Sign in to view this customer profile.");setLoading(false);return;}
    apiFetch("/v1/contacts/"+encodeURIComponent(params.contactId)+"/360?limit=50",{headers:{Authorization:"Bearer "+token}})
      .then(async r=>{if(!r.ok) throw new Error(r.status===404?"Contact not found in this workspace.":"Unable to load Customer 360 ("+r.status+").");return r.json();})
      .then(async d=>{setData(d);const cr=await apiFetch("/v1/contacts/"+encodeURIComponent(params.contactId)+"/consent",{headers:{Authorization:"Bearer "+token}});if(cr.ok){const cd=await cr.json();setConsents(cd.items||[]);}}).catch(e=>setError(e.message)).finally(()=>setLoading(false));
  },[params.contactId]);
  async function loadMoreActivity(){if(!data?.activity_next_cursor)return;const token=localStorage.getItem("vytron_token");if(!token)return;try{const r=await apiFetch("/v1/contacts/"+encodeURIComponent(params.contactId)+"/360?limit=50&activity_cursor="+encodeURIComponent(data.activity_next_cursor),{headers:{Authorization:"Bearer "+token}});const d=await r.json();if(!r.ok)throw new Error(d.detail||"Could not load more activity");setData(current=>current?{...current,activity:[...current.activity,...d.activity],activity_next_cursor:d.activity_next_cursor}:current);}catch(e){setError(e instanceof Error?e.message:"Could not load more activity");}}
  async function generateSummary(){
    const token=localStorage.getItem("vytron_token");if(!token)return;
    setAiBusy(true);setError("");setAiSummary("");
    try{
      const r=await apiFetch("/v1/ai/contact-summary",{method:"POST",headers:{"Content-Type":"application/json",Authorization:"Bearer "+token},body:JSON.stringify({contact_id:params.contactId,redact_personal_data:maskSummaryPII,include_recent_messages:true})});
      const d=await r.json();if(!r.ok)throw new Error(d.detail||"Could not generate Customer 360 summary.");
      setAiSummary(d.summary||"");setAiModelName(d.model||"");
    }catch(e){setError(e instanceof Error?e.message:"Could not generate local AI summary.");}
    finally{setAiBusy(false);}
  }
  async function updateConsent(channel:string,status:string){const token=localStorage.getItem("vytron_token");if(!token)return;setConsentBusy(true);try{const r=await apiFetch("/v1/contacts/"+encodeURIComponent(params.contactId)+"/consent",{method:"PUT",headers:{"Content-Type":"application/json",Authorization:"Bearer "+token},body:JSON.stringify({channel,status,source:"Customer 360"})});const d=await r.json();if(!r.ok)throw new Error(d.detail||"Consent update failed");setConsents(current=>[...current.filter(x=>x.channel!==channel),{channel,consent_status:status,source:"Customer 360"}]);}catch(e){setError(e instanceof Error?e.message:"Consent update failed");}finally{setConsentBusy(false);}}
  if(loading)return <main className="customer-page"><p>Loading Customer 360…</p></main>;
  if(error||!data)return <main className="customer-page"><Link href="/contacts">← Contacts</Link><p className="customer-error">{error||"No profile data."}</p></main>;
  const c=data.contact;
  return <main className="customer-page">
    <Link className="customer-back" href="/contacts">← All contacts</Link>
    <header className="customer-header"><div><p className="customer-eyebrow">CUSTOMER 360</p><h1>{c.full_name||"Unnamed contact"}</h1><p>{c.email||"No email"} · {c.phone||"No phone"} · {c.status||"Active"}</p></div><div className="customer-ai-actions"><label><input type="checkbox" checked={maskSummaryPII} onChange={e=>setMaskSummaryPII(e.target.checked)}/> Mask email/phone</label><button disabled={aiBusy} onClick={()=>void generateSummary()}>{aiBusy?"Generating…":"Generate local AI summary"}</button><Link href="/app/knowledge">Manage AI knowledge</Link></div></header>
    {aiSummary&&<section className="customer-panel customer-ai-summary"><h2>Local AI summary</h2><p>Generated with {aiModelName||"local Ollama"} · Not stored · Not sent. It summarizes current Customer 360 data and recent linked messages.</p><div>{aiSummary}</div></section>}
    <div className="customer-kpis"><div><b>{data.deals.length}</b><span>Deals</span></div><div><b>{data.tasks.length}</b><span>Tasks</span></div><div><b>{data.conversations.length}</b><span>Conversations</span></div><div><b>{data.activity.length}</b><span>Activity events</span></div></div>
    <div className="customer-grid">
      <section className="customer-panel"><h2>Deals</h2>{data.deals.length?data.deals.map((x,i)=><article className="customer-record" key={x.deal_id||i}><strong>{x.title||"Untitled deal"}</strong><span>{x.stage||"No stage"} · {x.status||"—"}</span><small>{x.value!=null?(x.currency||"")+" "+x.value:"Value not set"}</small></article>):<p>No linked deals.</p>}</section>
      <section className="customer-panel"><h2>Tasks</h2>{data.tasks.length?data.tasks.map((x,i)=><article className="customer-record" key={x.task_id||i}><strong>{x.title||"Untitled task"}</strong><span>{x.status||"Open"} · {x.priority||"Normal"}</span><small>Due {date(x.due_at)}</small></article>):<p>No linked tasks.</p>}</section>
      <section className="customer-panel"><h2>Conversations</h2>{data.conversations.length?data.conversations.map((x,i)=><article className="customer-record" key={x.conversation_id||i}><strong>{x.subject||x.channel||"Conversation"}</strong><span>{x.channel||"—"} · {x.status||"—"}</span><small>{x.last_message_preview||"No messages yet"}</small></article>):<p>No linked conversations.</p>}</section>
      <section className="customer-panel"><h2>Channel consent</h2><p>Consent is stored separately for each channel. No channel inherits another channel’s permission.</p>{["whatsapp","telegram","email","sms"].map(channel=>{const current=consents.find(x=>x.channel===channel)?.consent_status||"unknown";return <div className="customer-consent-row" key={channel}><strong>{channel.toUpperCase()}</strong><span>{current}</span><button disabled={consentBusy||current==="granted"} onClick={()=>void updateConsent(channel,"granted")}>Grant</button><button disabled={consentBusy||current==="withdrawn"} onClick={()=>void updateConsent(channel,"withdrawn")}>Withdraw</button></div>;})}</section>
      <section className="customer-panel customer-activity"><h2>Activity timeline</h2>{data.activity.length?data.activity.map((x,i)=><article className="customer-record" key={x.event_id||i}><strong>{x.title||x.event_type||"Activity"}</strong><span>{x.description||x.event_type||""}</span><small>{date(x.occurred_at)}</small></article>):<p>No activity recorded yet.</p>}{data.activity_next_cursor&&<button className="customer-load-more" onClick={()=>void loadMoreActivity()}>Load more activity</button>}</section>
    </div>
  </main>;
}
