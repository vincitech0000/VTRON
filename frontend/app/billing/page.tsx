"use client";
import { apiFetch } from "../../lib/api";
import { useEffect, useState } from "react";

const API = process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000";
type Payment = { payment_id:string; amount:string; currency:string; description?:string; status:string; utr?:string; payer_name?:string; review_note?:string };
export default function BillingPage() {
  const [token,setToken]=useState("");
  const [upi,setUpi]=useState(""); const [payee,setPayee]=useState(""); const [instructions,setInstructions]=useState("");
  const [qr,setQr]=useState<File|null>(null); const [qrUrl,setQrUrl]=useState("");
  const [amount,setAmount]=useState(""); const [description,setDescription]=useState("");
  const [payments,setPayments]=useState<Payment[]>([]); const [refs,setRefs]=useState<Record<string,string>>({});
  const [payer,setPayer]=useState<Record<string,string>>({}); const [message,setMessage]=useState(""); const [busy,setBusy]=useState(false);
  async function call(path:string, options:RequestInit={}) {
    const response=await apiFetch(API+path,{...options,headers:{...(options.body instanceof FormData?{}:{"Content-Type":"application/json"}),Authorization:"Bearer "+token,...options.headers}});
    const data=await response.json().catch(()=>({}));
    if(!response.ok) throw new Error(data.detail||"Request failed");
    return data;
  }
  async function refresh() {
    if(!token) return;
    const [settings,p]=await Promise.all([call("/v1/billing/upi/settings"),call("/v1/billing/payments")]);
    if(settings.configured){setUpi(settings.upi_id);setPayee(settings.payee_name);setInstructions(settings.instructions||"");}
    setPayments(p.items||[]);
    try { const res=await apiFetch(API+"/v1/billing/upi/qr",{headers:{Authorization:"Bearer "+token}}); if(res.ok){const blob=await res.blob();setQrUrl(URL.createObjectURL(blob));} } catch {}
  }
  useEffect(()=>{setToken(localStorage.getItem("vytron_token")||"");},[]);
  useEffect(()=>{if(token) refresh().catch(e=>setMessage(e.message));},[token]);
  async function saveQr(e:React.FormEvent) {
    e.preventDefault(); if(!qr){setMessage("Choose a QR image first.");return;}
    const form=new FormData();form.append("upi_id",upi);form.append("payee_name",payee);form.append("instructions",instructions);form.append("qr",qr);
    setBusy(true);try{await call("/v1/billing/upi/settings",{method:"PUT",body:form});setMessage("UPI QR settings saved.");await refresh();}catch(e:any){setMessage(e.message);}finally{setBusy(false);}
  }
  async function createPayment(e:React.FormEvent) {
    e.preventDefault();setBusy(true);try{await call("/v1/billing/payments",{method:"POST",body:JSON.stringify({amount,currency:"INR",description})});setAmount("");setDescription("");setMessage("Payment request created. Scan the QR and submit your UTR after paying.");await refresh();}catch(e:any){setMessage(e.message);}finally{setBusy(false);}
  }
  async function submitReference(id:string) {
    try{await call("/v1/billing/payments/"+id+"/submit-reference",{method:"POST",body:JSON.stringify({utr:refs[id],payer_name:payer[id]})});setMessage("UTR submitted for Owner review.");await refresh();}catch(e:any){setMessage(e.message);}
  }
  async function review(id:string,decision:"verified"|"rejected") {
    try{await call("/v1/billing/payments/"+id+"/review",{method:"POST",body:JSON.stringify({decision})});setMessage("Payment marked "+decision+".");await refresh();}catch(e:any){setMessage(e.message);}
  }
  return <main style={{maxWidth:1000,margin:"40px auto",padding:24,color:"#172033",fontFamily:"Arial,sans-serif"}}>
    <a href="/app" style={{color:"#52617a"}}>← Back to workspace</a><h1>UPI payments</h1><p>Configure a QR code, collect payment references and review them manually.</p>
    {message&&<p role="status" style={{padding:12,background:"#eef4ff",borderRadius:8}}>{message}</p>}
    {!token&&<p>Sign in first. The authenticated access token must be stored as <code>vytron_token</code> after login.</p>}
    <section style={{border:"1px solid #dce2eb",borderRadius:12,padding:20,marginTop:20}}>
      <h2>Owner: UPI receiving details</h2><form onSubmit={saveQr} style={{display:"grid",gap:12,maxWidth:600}}>
        <label>UPI ID<input required value={upi} onChange={e=>setUpi(e.target.value)} placeholder="name@bank" style={field}/></label>
        <label>Payee name<input required value={payee} onChange={e=>setPayee(e.target.value)} style={field}/></label>
        <label>Payment instructions<textarea value={instructions} onChange={e=>setInstructions(e.target.value)} style={field}/></label>
        <label>UPI QR image (PNG/JPEG/WebP, max 2 MB)<input type="file" accept="image/png,image/jpeg,image/webp" onChange={e=>setQr(e.target.files?.[0]||null)} style={field}/></label>
        <button disabled={!token||busy} style={primary}>Save UPI QR</button></form>
      {qrUrl&&<div style={{marginTop:16}}><p>Current QR code</p><img src={qrUrl} alt="Workspace UPI QR code" style={{width:220,height:220,objectFit:"contain",border:"1px solid #ddd",borderRadius:8}}/></div>}
    </section>
    <section style={{border:"1px solid #dce2eb",borderRadius:12,padding:20,marginTop:20}}>
      <h2>Create a payment request</h2><form onSubmit={createPayment} style={{display:"flex",gap:12,flexWrap:"wrap"}}>
        <input required type="number" min="1" step="0.01" placeholder="Amount in INR" value={amount} onChange={e=>setAmount(e.target.value)} style={field}/>
        <input placeholder="Description" value={description} onChange={e=>setDescription(e.target.value)} style={field}/>
        <button disabled={!token||busy} style={primary}>Create payment</button>
      </form>
      <p>Scan the Owner-configured QR using a UPI app. Payment confirmation is manual; submit the UTR below.</p>
    </section>
    <section style={{marginTop:24}}><h2>Payment records</h2>{payments.length===0?<p>No payment records yet.</p>:payments.map(p=><article key={p.payment_id} style={{border:"1px solid #dce2eb",borderRadius:10,padding:16,marginTop:12}}>
      <div style={{display:"flex",justifyContent:"space-between",gap:12,flexWrap:"wrap"}}><b>₹{p.amount} {p.description?"· "+p.description:""}</b><b>{p.status.toUpperCase()}</b></div>
      {p.utr&&<p>UTR: {p.utr} · Payer: {p.payer_name}</p>}{p.review_note&&<p>Review note: {p.review_note}</p>}
      {["awaiting_payment","rejected"].includes(p.status)&&<div style={{display:"flex",gap:8,flexWrap:"wrap",marginTop:10}}><input placeholder="UTR / transaction reference" value={refs[p.payment_id]||""} onChange={e=>setRefs(v=>({...v,[p.payment_id]:e.target.value}))} style={field}/><input placeholder="Payer name" value={payer[p.payment_id]||""} onChange={e=>setPayer(v=>({...v,[p.payment_id]:e.target.value}))} style={field}/><button onClick={()=>submitReference(p.payment_id)} style={primary}>Submit UTR</button></div>}
      {p.status==="submitted"&&<div style={{display:"flex",gap:8,marginTop:10}}><button onClick={()=>review(p.payment_id,"verified")} style={primary}>Verify received</button><button onClick={()=>review(p.payment_id,"rejected")} style={secondary}>Reject</button></div>}
    </article>)}</section>
  </main>;
}
const field:React.CSSProperties={padding:10,border:"1px solid #cbd5e1",borderRadius:7,minWidth:180};
const primary:React.CSSProperties={padding:"10px 16px",background:"#1d4ed8",color:"white",border:0,borderRadius:7,cursor:"pointer"};
const secondary:React.CSSProperties={padding:"10px 16px",background:"#f1f5f9",border:"1px solid #cbd5e1",borderRadius:7,cursor:"pointer"};
