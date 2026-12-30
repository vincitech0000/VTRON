"use client";
import { useCallback, useEffect, useState } from "react";
import { ContactRound, Search, RefreshCw, AlertCircle, ArrowUpRight, UserRound } from "lucide-react";
const API=process.env.NEXT_PUBLIC_API_BASE_URL||"http://localhost:8000";
type Contact={contact_id:string;full_name?:string;email?:string;phone?:string;status?:string;tags?:string[]};
export default function ContactsPage(){
 const [items,setItems]=useState<Contact[]>([]),[query,setQuery]=useState(""),[notice,setNotice]=useState(""),[loading,setLoading]=useState(true);
 const headers=useCallback(():Record<string,string>=>{const token=typeof window!=="undefined"?localStorage.getItem("vytron_token"):null;return token?{Authorization:"Bearer "+token}:{};},[]);
 const load=useCallback(async()=>{setLoading(true);setNotice("");try{const r=await fetch(API+"/v1/contacts?limit=200",{headers:headers(),cache:"no-store"});const d=await r.json();if(!r.ok)throw new Error(d.detail||"Could not load contacts. Sign in and try again.");setItems(d.items||[]);}catch(e){setNotice(e instanceof Error?e.message:"Could not load contacts.");}finally{setLoading(false);}},[headers]);
 useEffect(()=>{void load();},[load]);
 const visible=items.filter(c=>[c.full_name,c.email,c.phone,...(c.tags||[])].join(" ").toLowerCase().includes(query.toLowerCase()));
 return <main className="vy-c360"><header className="vy-c360-head"><div><div className="vy-c360-kicker"><ContactRound size={14}/> CUSTOMER RELATIONSHIPS</div><h1>Contacts</h1><p>Open a customer profile to see their conversations, deals, tasks and timeline.</p></div><button onClick={()=>void load()} className="vy-c360-refresh"><RefreshCw size={15}/> Refresh</button></header>
 {notice&&<div className="vy-c360-alert"><AlertCircle size={16}/>{notice}</div>}
 <section className="vy-c360-panel"><div className="vy-c360-tools"><b>All contacts <span>{items.length}</span></b><label><Search size={15}/><input value={query} onChange={e=>setQuery(e.target.value)} placeholder="Search name, email, phone or tag"/></label></div>
 {loading?<div className="vy-c360-empty">Loading contacts…</div>:visible.length===0?<div className="vy-c360-empty">{items.length?"No contacts match your search.":"No contacts found in this workspace yet."}</div>:<div className="vy-c360-list">{visible.map(c=><a className="vy-c360-contact" href={"/app/contacts/"+c.contact_id} key={c.contact_id}><div className="vy-c360-avatar"><UserRound size={18}/></div><div className="vy-c360-contact-copy"><b>{c.full_name||"Unnamed contact"}</b><small>{[c.email,c.phone].filter(Boolean).join(" · ")||"No email or phone added"}</small><div>{(c.tags||[]).slice(0,4).map(t=><i key={t}>{t}</i>)}</div></div><ArrowUpRight size={16}/></a>)}</div>}
 </section></main>;
}