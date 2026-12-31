"use client";
import { apiFetch } from "../../lib/api";
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

const API=process.env.NEXT_PUBLIC_API_BASE_URL||"http://localhost:8000";
type Contact={contact_id:string;full_name?:string};
type Deal={deal_id:string;title:string;contact_id?:string;pipeline?:string;stage?:string;value?:string;currency?:string;status?:string;updated_at?:string};
const blank={title:"",contact_id:"",pipeline:"Sales",stage:"Qualification",value:"",currency:"INR",status:"open"};
export default function DealsPage(){
 const [token,setToken]=useState("");const [items,setItems]=useState<Deal[]>([]);const [contacts,setContacts]=useState<Contact[]>([]);
 const [form,setForm]=useState(blank);const [editing,setEditing]=useState<string|null>(null);const [loading,setLoading]=useState(true);const [busy,setBusy]=useState(false);const [notice,setNotice]=useState("");
 const headers=useCallback(()=>({"Content-Type":"application/json",...(token?{Authorization:"Bearer "+token}:{})}),[token]);
 const call=useCallback(async(path:string,options:RequestInit={})=>{const r=await apiFetch(API+path,{...options,headers:{...headers(),...options.headers}});const d=await r.json().catch(()=>({}));if(!r.ok)throw new Error(d.detail||"Request failed ("+r.status+")");return d;},[headers]);
 const load=useCallback(async()=>{setLoading(true);try{const [d,c]=await Promise.all([call("/v1/deals?limit=200"),call("/v1/contacts?limit=200")]);setItems(d.items||[]);setContacts(c.items||[]);}catch(e){setNotice(e instanceof Error?e.message:"Unable to load deals.");}finally{setLoading(false);}},[call]);
 useEffect(()=>{const t=localStorage.getItem("vytron_token")||"";setToken(t);},[]);
 useEffect(()=>{if(token)void load();else setLoading(false);},[token,load]);
 async function save(e:React.FormEvent){e.preventDefault();setBusy(true);setNotice("");try{const data={title:form.title,contact_id:form.contact_id||null,pipeline:form.pipeline,stage:form.stage,value:form.value||null,currency:form.currency,status:form.status};if(editing)await call("/v1/deals/"+editing,{method:"PATCH",body:JSON.stringify({data})});else await call("/v1/deals",{method:"POST",body:JSON.stringify({data})});setForm(blank);setEditing(null);setNotice(editing?"Deal updated.":"Deal created.");await load();}catch(e){setNotice(e instanceof Error?e.message:"Could not save deal.");}finally{setBusy(false);}}
 function edit(d:Deal){setEditing(d.deal_id);setForm({title:d.title||"",contact_id:d.contact_id||"",pipeline:d.pipeline||"Sales",stage:d.stage||"Qualification",value:d.value||"",currency:d.currency||"INR",status:d.status||"open"});window.scrollTo({top:0,behavior:"smooth"});}
 async function remove(d:Deal){if(!window.confirm("Delete deal “"+d.title+"”?"))return;setBusy(true);try{await call("/v1/deals/"+d.deal_id,{method:"DELETE"});setNotice("Deal deleted.");await load();}catch(e){setNotice(e instanceof Error?e.message:"Could not delete deal.");}finally{setBusy(false);}}
 return <main className="customer-page"><header className="customer-header"><div><p className="customer-eyebrow">SALES PIPELINE</p><h1>Deals</h1><p>Create and manage opportunities, values, stages and customer links.</p></div><Link href="/app/contacts">Open contacts</Link></header>
 {notice&&<p role="status" className="customer-panel">{notice}</p>}
 {!token&&<p className="customer-error">Sign in to manage deals.</p>}
 {token&&<section className="customer-panel"><h2>{editing?"Edit deal":"Create deal"}</h2><form onSubmit={save} className="campaign-form">
 <label>Deal title<input required minLength={2} maxLength={240} value={form.title} onChange={e=>setForm({...form,title:e.target.value})}/></label>
 <label>Contact<select value={form.contact_id} onChange={e=>setForm({...form,contact_id:e.target.value})}><option value="">Not linked</option>{contacts.map(c=><option key={c.contact_id} value={c.contact_id}>{c.full_name||c.contact_id}</option>)}</select></label>
 <div className="customer-table-head"><label>Pipeline<input value={form.pipeline} onChange={e=>setForm({...form,pipeline:e.target.value})}/></label><label>Stage<select value={form.stage} onChange={e=>setForm({...form,stage:e.target.value})}>{["Qualification","Discovery","Proposal","Negotiation","Won","Lost"].map(x=><option key={x}>{x}</option>)}</select></label><label>Value<input type="number" min="0" step="0.01" value={form.value} onChange={e=>setForm({...form,value:e.target.value})}/></label><label>Currency<input maxLength={3} value={form.currency} onChange={e=>setForm({...form,currency:e.target.value.toUpperCase()})}/></label></div>
 <label>Status<select value={form.status} onChange={e=>setForm({...form,status:e.target.value})}><option value="open">Open</option><option value="won">Won</option><option value="lost">Lost</option></select></label>
 <div><button disabled={busy} type="submit">{busy?"Saving…":editing?"Save changes":"Create deal"}</button>{editing&&<button type="button" disabled={busy} onClick={()=>{setEditing(null);setForm(blank);}}>Cancel</button>}</div></form></section>}
 <section className="customer-panel"><h2>Workspace deals <span>{items.length}</span></h2>{loading?<p>Loading deals…</p>:items.length===0?<p>No deals yet. Create the first opportunity above.</p>:<div className="customer-table"><div className="customer-table-head"><span>Deal</span><span>Contact</span><span>Stage</span><span>Value</span><span>Status</span><span>Actions</span></div>{items.map(d=><div className="customer-table-row" key={d.deal_id}><strong>{d.title||"Untitled deal"}</strong><span>{d.contact_id?contacts.find(c=>c.contact_id===d.contact_id)?.full_name||<Link href={"/app/contacts/"+d.contact_id}>View contact</Link>:"—"}</span><span>{d.stage||"—"}</span><span>{d.value?((d.currency||"INR")+" "+d.value):"—"}</span><span>{d.status||"open"}</span><span><button onClick={()=>edit(d)} disabled={busy}>Edit</button> <button onClick={()=>void remove(d)} disabled={busy}>Delete</button></span></div>)}</div>}</section></main>;
}
