"use client";
import { apiFetch } from "../../lib/api";
import Link from "next/link";
import { useEffect, useState } from "react";

type Contact = { contact_id:string; full_name?:string; email?:string; phone?:string; status?:string };
export default function ContactsPage() {
  const [items,setItems]=useState<Contact[]>([]);
  const [loading,setLoading]=useState(true);
  const [error,setError]=useState("");
  useEffect(()=>{
    const token=localStorage.getItem("vytron_token");
    if(!token){setError("Sign in to view workspace contacts.");setLoading(false);return;}
    apiFetch("/v1/contacts?limit=200",{headers:{Authorization:"Bearer "+token}})
      .then(async r=>{if(!r.ok) throw new Error("Unable to load contacts ("+r.status+").");return r.json();})
      .then(d=>setItems(d.items||[])).catch(e=>setError(e.message)).finally(()=>setLoading(false));
  },[]);
  return <main className="customer-page">
    <header className="customer-header"><div><p className="customer-eyebrow">WORKSPACE</p><h1>Contacts</h1><p>Open a customer profile to see their complete relationship history.</p></div></header>
    <section className="customer-panel">
      {loading?<p>Loading contacts…</p>:error?<p className="customer-error">{error}</p>:items.length===0?<p>No contacts found in this workspace yet.</p>:
      <div className="customer-table"><div className="customer-table-head"><span>Name</span><span>Email</span><span>Phone</span><span>Status</span></div>
      {items.map(c=><Link className="customer-table-row" href={"/contacts/"+c.contact_id} key={c.contact_id}><strong>{c.full_name||"Unnamed contact"}</strong><span>{c.email||"—"}</span><span>{c.phone||"—"}</span><span>{c.status||"Active"}</span></Link>)}</div>}
    </section>
  </main>;
}
