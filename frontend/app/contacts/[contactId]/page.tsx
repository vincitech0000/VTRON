"use client";
import Link from "next/link";
import { useEffect, useState } from "react";
import { useParams } from "next/navigation";

type Row={ [key:string]:any };
type Profile={contact:Row;deals:Row[];tasks:Row[];conversations:Row[];activity:Row[]};
function date(v?:string){if(!v)return "—";const d=new Date(v);return Number.isNaN(d.getTime())?"—":d.toLocaleString();}
export default function Customer360Page(){
  const params=useParams<{contactId:string}>();
  const [data,setData]=useState<Profile|null>(null);
  const [error,setError]=useState("");
  const [loading,setLoading]=useState(true);
  useEffect(()=>{
    const token=localStorage.getItem("vytron_token");
    if(!token){setError("Sign in to view this customer profile.");setLoading(false);return;}
    fetch("/v1/contacts/"+encodeURIComponent(params.contactId)+"/360?limit=50",{headers:{Authorization:"Bearer "+token}})
      .then(async r=>{if(!r.ok) throw new Error(r.status===404?"Contact not found in this workspace.":"Unable to load Customer 360 ("+r.status+").");return r.json();})
      .then(setData).catch(e=>setError(e.message)).finally(()=>setLoading(false));
  },[params.contactId]);
  if(loading)return <main className="customer-page"><p>Loading Customer 360…</p></main>;
  if(error||!data)return <main className="customer-page"><Link href="/app/contacts">← Contacts</Link><p className="customer-error">{error||"No profile data."}</p></main>;
  const c=data.contact;
  return <main className="customer-page">
    <Link className="customer-back" href="/app/contacts">← All contacts</Link>
    <header className="customer-header"><div><p className="customer-eyebrow">CUSTOMER 360</p><h1>{c.full_name||"Unnamed contact"}</h1><p>{c.email||"No email"} · {c.phone||"No phone"} · {c.status||"Active"}</p></div></header>
    <div className="customer-kpis"><div><b>{data.deals.length}</b><span>Deals</span></div><div><b>{data.tasks.length}</b><span>Tasks</span></div><div><b>{data.conversations.length}</b><span>Conversations</span></div><div><b>{data.activity.length}</b><span>Activity events</span></div></div>
    <div className="customer-grid">
      <section className="customer-panel"><h2>Deals</h2>{data.deals.length?data.deals.map((x,i)=><article className="customer-record" key={x.deal_id||i}><strong>{x.title||"Untitled deal"}</strong><span>{x.stage||"No stage"} · {x.status||"—"}</span><small>{x.value!=null?(x.currency||"")+" "+x.value:"Value not set"}</small></article>):<p>No linked deals.</p>}</section>
      <section className="customer-panel"><h2>Tasks</h2>{data.tasks.length?data.tasks.map((x,i)=><article className="customer-record" key={x.task_id||i}><strong>{x.title||"Untitled task"}</strong><span>{x.status||"Open"} · {x.priority||"Normal"}</span><small>Due {date(x.due_at)}</small></article>):<p>No linked tasks.</p>}</section>
      <section className="customer-panel"><h2>Conversations</h2>{data.conversations.length?data.conversations.map((x,i)=><article className="customer-record" key={x.conversation_id||i}><strong>{x.subject||x.channel||"Conversation"}</strong><span>{x.channel||"—"} · {x.status||"—"}</span><small>{x.last_message_preview||"No messages yet"}</small></article>):<p>No linked conversations.</p>}</section>
      <section className="customer-panel customer-activity"><h2>Activity timeline</h2>{data.activity.length?data.activity.map((x,i)=><article className="customer-record" key={x.event_id||i}><strong>{x.title||x.event_type||"Activity"}</strong><span>{x.description||x.event_type||""}</span><small>{date(x.occurred_at)}</small></article>):<p>No activity recorded yet.</p>}</section>
    </div>
  </main>;
}
