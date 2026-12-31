"use client";

import Link from "next/link";
import { FormEvent, useEffect, useState } from "react";

const API = process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000";

export default function InvitationPage() {
  const [token,setToken]=useState("");
  const [displayName,setDisplayName]=useState("");
  const [password,setPassword]=useState("");
  const [busy,setBusy]=useState(false);
  const [error,setError]=useState("");
  const [notice,setNotice]=useState("");

  useEffect(()=>{
    const value=new URLSearchParams(window.location.search).get("token")||"";
    setToken(value);
    if(!value)setError("This invitation link is missing its token.");
  },[]);

  async function accept(event:FormEvent) {
    event.preventDefault();setBusy(true);setError("");setNotice("");
    try {
      const response=await fetch(API+"/v1/team/invitations/accept",{
        method:"POST",headers:{"Content-Type":"application/json"},
        body:JSON.stringify({token,display_name:displayName,password}),
      });
      const data=await response.json().catch(()=>({}));
      if(!response.ok)throw new Error(data.detail||"Could not accept invitation.");
      setNotice("Invitation accepted. Sign in with your new workspace account.");
      window.location.assign("/login");
    } catch(e) { setError(e instanceof Error?e.message:"Could not accept invitation."); }
    finally { setBusy(false); }
  }

  return <main style={{minHeight:"100vh",display:"grid",placeItems:"center",background:"#f5f7fb",padding:24}}>
    <section style={{width:"100%",maxWidth:440,background:"white",border:"1px solid #e5e7eb",borderRadius:20,padding:28,boxShadow:"0 12px 32px rgba(15,23,42,.06)"}}>
      <div style={{fontSize:12,fontWeight:800,letterSpacing:".16em",color:"#4f46e5"}}>VYTRON WORKSPACE</div>
      <h1 style={{fontSize:30,fontWeight:750,margin:"10px 0 4px"}}>Accept invitation</h1>
      <p style={{color:"#64748b",fontSize:14,marginBottom:24}}>Set your name and password to join the workspace.</p>
      {error&&<p role="alert" style={{background:"#fef2f2",color:"#b42318",padding:12,borderRadius:10}}>{error}</p>}
      {notice&&<p role="status" style={{background:"#eef2ff",color:"#3730a3",padding:12,borderRadius:10}}>{notice}</p>}
      <form onSubmit={accept} style={{display:"grid",gap:14}}>
        <label style={{display:"grid",gap:6,fontSize:13,fontWeight:600}}>Display name<input required maxLength={120} value={displayName} onChange={e=>setDisplayName(e.target.value)} style={{padding:12,border:"1px solid #cbd5e1",borderRadius:10}}/></label>
        <label style={{display:"grid",gap:6,fontSize:13,fontWeight:600}}>Password (12 characters minimum)<input type="password" minLength={12} required autoComplete="new-password" value={password} onChange={e=>setPassword(e.target.value)} style={{padding:12,border:"1px solid #cbd5e1",borderRadius:10}}/></label>
        <button disabled={busy||!token} style={{padding:12,borderRadius:10,background:"#4f46e5",color:"white",fontWeight:700}}>{busy?"Please wait…":"Accept invitation"}</button>
      </form>
      <p style={{fontSize:13,color:"#64748b",marginTop:22}}>Already joined? <Link href="/login" style={{color:"#4f46e5",fontWeight:700}}>Sign in</Link></p>
    </section>
  </main>;
}
