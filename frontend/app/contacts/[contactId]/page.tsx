"use client";
import { useCallback, useEffect, useState } from "react";
import { useParams } from "next/navigation";
import { ArrowLeft, UserRound, Mail, Phone, BriefcaseBusiness, CalendarCheck, MessageSquare, Clock3, RefreshCw, AlertCircle } from "lucide-react";
const API=process.env.NEXT_PUBLIC_API_BASE_URL||"http://localhost:8000";
type Row=Record<string,any>;
type Profile={contact:Row;deals:Row[];tasks:Row[];conversations:Row[];activity:Row[]};
const stamp=(v?:string)=>v?new Date(v).toLocaleString(): "—";
export default function Customer360Page(){
 const params=useParams<{contactId:string}>(),id=params.contactId;
 const [data,setData]=useState<Profile|null>(null),[notice,setNotice]=useState(""),[loading,setLoading]=useState(true);
 const headers=useCallback(():Record<string,string>=>{const token=typeof window!=="undefined"?localStorage.getItem("vytron_token"):null;return token?{Authorization:"Bearer "+token}:{};},[]);
 const load=useCallback(async()=>{setLoading(true);setNotice("");try{const r=await fetch(API+"/v1/contacts/"+id+"/360?limit=100",{headers:headers(),cache:"no-store"});const d=await r.json();if(!r.ok)throw new Error(d.detail||"Could not load customer profile.");setData(d);}catch(e){setNotice(e instanceof Error?e.message:"Could not load customer profile.");}finally{setLoading(false);}},[headers,id]);
 useEffect(()=>{void load();},[load]);
 const c=data?.contact||{};
 return <main className="vy-c360"><a className="vy-c360-back" href="/app/contacts"><ArrowLeft size={15}/> All contacts</a>
 {notice&&<div className="vy-c360-alert"><AlertCircle size={16}/>{notice}</div>}
 {loading?<div className="vy-c360-panel vy-c360-empty">Loading customer profile…</div>:data&&<><header className="vy-c360-profile-head"><div className="vy-c360-big-avatar"><UserRound size={27}/></div><div className="vy-c360-profile-title"><div className="vy-c360-kicker">CUSTOMER 360 PROFILE</div><h1>{c.full_name||"Unnamed contact"}</h1><p>{c.status||"Contact"} · Added {stamp(c.created_at)}</p></div><button className="vy-c360-refresh" onClick={()=>void load()}><RefreshCw size={15}/> Refresh</button></header>
 <section className="vy-c360-summary"><div><Mail size={16}/><span><small>Email</small><b>{c.email||"Not provided"}</b></span></div><div><Phone size={16}/><span><small>Phone</small><b>{c.phone||"Not provided"}</b></span></div><div><UserRound size={16}/><span><small>Contact ID</small><b className="vy-c360-id">{id}</b></span></div></section>
 <div className="vy-c360-grid"><section className="vy-c360-panel"><h2><BriefcaseBusiness size={16}/> Deals <span>{data.deals.length}</span></h2>{data.deals.length?data.deals.map(x=><article className="vy-c360-row" key={x.deal_id}><b>{x.title||"Untitled deal"}</b><small>{[x.pipeline,x.stage,x.status].filter(Boolean).join(" · ")}</small><strong>{x.value!=null?(x.currency||"")+" "+x.value:"Value not set"}</strong></article>):<div className="vy-c360-empty">No linked deals indexed yet.</div>}</section>
 <section className="vy-c360-panel"><h2><CalendarCheck size={16}/> Tasks <span>{data.tasks.length}</span></h2>{data.tasks.length?data.tasks.map(x=><article className="vy-c360-row" key={x.task_id}><b>{x.title||"Untitled task"}</b><small>{[x.status,x.priority].filter(Boolean).join(" · ")}</small><strong>Due {stamp(x.due_at)}</strong></article>):<div className="vy-c360-empty">No linked tasks indexed yet.</div>}</section>
 <section className="vy-c360-panel"><h2><MessageSquare size={16}/> Conversations <span>{data.conversations.length}</span></h2>{data.conversations.length?data.conversations.map(x=><article className="vy-c360-row" key={x.conversation_id}><b>{x.subject||x.last_message_preview||"Conversation"}</b><small>{[x.channel,x.status,x.priority].filter(Boolean).join(" · ")}</small><strong>Updated {stamp(x.updated_at)}</strong></article>):<div className="vy-c360-empty">No linked conversations indexed yet.</div>}</section>
 <section className="vy-c360-panel"><h2><Clock3 size={16}/> Activity timeline <span>{data.activity.length}</span></h2>{data.activity.length?data.activity.map(x=><article className="vy-c360-activity" key={x.event_id}><i/><div><b>{x.title}</b><p>{x.description}</p><small>{x.event_type} · {stamp(x.occurred_at)}</small></div></article>):<div className="vy-c360-empty">New linked activity will appear here as it is recorded.</div>}</section></div></>}
 </main>;
}