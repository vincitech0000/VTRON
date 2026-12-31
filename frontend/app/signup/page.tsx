"use client";

import Link from "next/link";
import { FormEvent, useState } from "react";

const API = process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000";

export default function SignupPage() {
  const [tenantName,setTenantName]=useState("");
  const [displayName,setDisplayName]=useState("");
  const [email,setEmail]=useState("");
  const [password,setPassword]=useState("");
  const [code,setCode]=useState("");
  const [challengeId,setChallengeId]=useState("");
  const [step,setStep]=useState<"details"|"verify">("details");
  const [busy,setBusy]=useState(false);
  const [error,setError]=useState("");
  const [notice,setNotice]=useState("");

  async function createWorkspace(event:FormEvent) {
    event.preventDefault();setBusy(true);setError("");setNotice("");
    try {
      const response=await fetch(API+"/v1/auth/signup",{
        method:"POST",headers:{"Content-Type":"application/json"},
        body:JSON.stringify({tenant_name:tenantName,display_name:displayName,email,password}),
      });
      const data=await response.json().catch(()=>({}));
      if(!response.ok)throw new Error(data.detail||"Could not start signup.");
      setChallengeId(data.challenge_id);setStep("verify");
      setNotice("A one-time code has been sent to your email address.");
    } catch(e) { setError(e instanceof Error?e.message:"Could not start signup."); }
    finally { setBusy(false); }
  }

  async function verify(event:FormEvent) {
    event.preventDefault();setBusy(true);setError("");setNotice("");
    try {
      const response=await fetch(API+"/v1/auth/signup/verify",{
        method:"POST",headers:{"Content-Type":"application/json"},
        body:JSON.stringify({email,challenge_id:challengeId,code}),
      });
      const data=await response.json().catch(()=>({}));
      if(!response.ok)throw new Error(data.detail||"Email verification failed.");
      setNotice("Workspace created. Sign in to finish your secure login.");
      window.location.assign("/login");
    } catch(e) { setError(e instanceof Error?e.message:"Email verification failed."); }
    finally { setBusy(false); }
  }

  return <main style={{minHeight:"100vh",display:"grid",placeItems:"center",background:"#f5f7fb",padding:24}}>
    <section style={{width:"100%",maxWidth:480,background:"white",border:"1px solid #e5e7eb",borderRadius:20,padding:28,boxShadow:"0 12px 32px rgba(15,23,42,.06)"}}>
      <div style={{fontSize:12,fontWeight:800,letterSpacing:".16em",color:"#4f46e5"}}>VYTRON WORKSPACE</div>
      <h1 style={{fontSize:30,fontWeight:750,margin:"10px 0 4px"}}>Create workspace</h1>
      <p style={{color:"#64748b",fontSize:14,marginBottom:24}}>Verify your email to register the workspace owner account.</p>
      {error&&<p role="alert" style={{background:"#fef2f2",color:"#b42318",padding:12,borderRadius:10}}>{error}</p>}
      {notice&&<p role="status" style={{background:"#eef2ff",color:"#3730a3",padding:12,borderRadius:10}}>{notice}</p>}
      {step==="details"?<form onSubmit={createWorkspace} style={{display:"grid",gap:12}}>
        <label style={{display:"grid",gap:6,fontSize:13,fontWeight:600}}>Workspace name<input required minLength={2} maxLength={120} value={tenantName} onChange={e=>setTenantName(e.target.value)} style={{padding:11,border:"1px solid #cbd5e1",borderRadius:10}}/></label>
        <label style={{display:"grid",gap:6,fontSize:13,fontWeight:600}}>Your name<input required maxLength={120} value={displayName} onChange={e=>setDisplayName(e.target.value)} style={{padding:11,border:"1px solid #cbd5e1",borderRadius:10}}/></label>
        <label style={{display:"grid",gap:6,fontSize:13,fontWeight:600}}>Email<input type="email" required autoComplete="email" value={email} onChange={e=>setEmail(e.target.value)} style={{padding:11,border:"1px solid #cbd5e1",borderRadius:10}}/></label>
        <label style={{display:"grid",gap:6,fontSize:13,fontWeight:600}}>Password (12 characters minimum)<input type="password" minLength={12} required autoComplete="new-password" value={password} onChange={e=>setPassword(e.target.value)} style={{padding:11,border:"1px solid #cbd5e1",borderRadius:10}}/></label>
        <button disabled={busy} style={{padding:12,borderRadius:10,background:"#4f46e5",color:"white",fontWeight:700}}>{busy?"Please wait…":"Send verification code"}</button>
      </form>:<form onSubmit={verify} style={{display:"grid",gap:12}}>
        <label style={{display:"grid",gap:6,fontSize:13,fontWeight:600}}>Six-digit code<input inputMode="numeric" autoComplete="one-time-code" pattern="[0-9]{6}" minLength={6} maxLength={6} required value={code} onChange={e=>setCode(e.target.value.replace(/\D/g,"").slice(0,6))} style={{padding:12,border:"1px solid #cbd5e1",borderRadius:10,letterSpacing:".3em",fontSize:20}}/></label>
        <button disabled={busy||code.length!==6} style={{padding:12,borderRadius:10,background:"#4f46e5",color:"white",fontWeight:700}}>{busy?"Verifying…":"Verify and create workspace"}</button>
      </form>}
      <p style={{fontSize:13,color:"#64748b",marginTop:22}}>Already have a workspace? <Link href="/login" style={{color:"#4f46e5",fontWeight:700}}>Sign in</Link></p>
    </section>
  </main>;
}
