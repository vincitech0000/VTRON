"use client";

import Link from "next/link";
import { FormEvent, useState } from "react";
import { storeAuthTokens } from "../../lib/api";

const API = process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000";

export default function LoginPage() {
  const [email,setEmail]=useState("");
  const [password,setPassword]=useState("");
  const [code,setCode]=useState("");
  const [challengeId,setChallengeId]=useState("");
  const [step,setStep]=useState<"credentials"|"otp">("credentials");
  const [busy,setBusy]=useState(false);
  const [error,setError]=useState("");
  const [notice,setNotice]=useState("");

  async function signIn(event:FormEvent) {
    event.preventDefault(); setBusy(true); setError(""); setNotice("");
    try {
      const response=await fetch(API+"/v1/auth/login",{
        method:"POST",headers:{"Content-Type":"application/json"},credentials:"include",
        body:JSON.stringify({email,password}),cache:"no-store",
      });
      const data=await response.json().catch(()=>({}));
      if(!response.ok)throw new Error(data.detail||"Sign-in failed.");
      setChallengeId(data.challenge_id);setStep("otp");
      setNotice("A one-time verification code has been sent to your email.");
    } catch(e) { setError(e instanceof Error?e.message:"Could not sign in."); }
    finally { setBusy(false); }
  }

  async function verify(event:FormEvent) {
    event.preventDefault();setBusy(true);setError("");setNotice("");
    try {
      const response=await fetch(API+"/v1/auth/verify-otp",{
        method:"POST",headers:{"Content-Type":"application/json"},credentials:"include",
        body:JSON.stringify({email,challenge_id:challengeId,code}),cache:"no-store",
      });
      const data=await response.json().catch(()=>({}));
      if(!response.ok)throw new Error(data.detail||"Verification failed.");
      if(!data.access_token)throw new Error("The server did not return a complete session.");
      storeAuthTokens(data);
      window.location.assign("/app");
    } catch(e) { setError(e instanceof Error?e.message:"Could not verify the code."); }
    finally { setBusy(false); }
  }

  return <main style={{minHeight:"100vh",display:"grid",placeItems:"center",background:"#f5f7fb",padding:24}}>
    <section style={{width:"100%",maxWidth:440,background:"white",border:"1px solid #e5e7eb",borderRadius:20,padding:28,boxShadow:"0 12px 32px rgba(15,23,42,.06)"}}>
      <div style={{fontSize:12,fontWeight:800,letterSpacing:".16em",color:"#4f46e5"}}>VYTRON WORKSPACE</div>
      <h1 style={{fontSize:30,fontWeight:750,margin:"10px 0 4px"}}>Sign in</h1>
      <p style={{color:"#64748b",fontSize:14,marginBottom:24}}>Access your customer operations workspace.</p>
      {error&&<p role="alert" style={{background:"#fef2f2",color:"#b42318",padding:12,borderRadius:10}}>{error}</p>}
      {notice&&<p role="status" style={{background:"#eef2ff",color:"#3730a3",padding:12,borderRadius:10}}>{notice}</p>}
      {step==="credentials"?<form onSubmit={signIn} style={{display:"grid",gap:14}}>
        <label style={{display:"grid",gap:6,fontSize:13,fontWeight:600}}>Email<input type="email" required autoComplete="username" value={email} onChange={e=>setEmail(e.target.value)} style={{padding:12,border:"1px solid #cbd5e1",borderRadius:10}}/></label>
        <label style={{display:"grid",gap:6,fontSize:13,fontWeight:600}}>Password<input type="password" required autoComplete="current-password" value={password} onChange={e=>setPassword(e.target.value)} style={{padding:12,border:"1px solid #cbd5e1",borderRadius:10}}/></label>
        <button disabled={busy} style={{padding:12,borderRadius:10,background:"#4f46e5",color:"white",fontWeight:700}}>{busy?"Please wait…":"Continue"}</button>
      </form>:<form onSubmit={verify} style={{display:"grid",gap:14}}>
        <label style={{display:"grid",gap:6,fontSize:13,fontWeight:600}}>Six-digit email code<input inputMode="numeric" autoComplete="one-time-code" pattern="[0-9]{6}" minLength={6} maxLength={6} required value={code} onChange={e=>setCode(e.target.value.replace(/\D/g,"").slice(0,6))} style={{padding:12,border:"1px solid #cbd5e1",borderRadius:10,letterSpacing:".3em",fontSize:20}}/></label>
        <button disabled={busy||code.length!==6} style={{padding:12,borderRadius:10,background:"#4f46e5",color:"white",fontWeight:700}}>{busy?"Verifying…":"Verify and sign in"}</button>
        <button type="button" disabled={busy} onClick={()=>{setStep("credentials");setCode("");setNotice("");}} style={{padding:10,color:"#475569"}}>Back</button>
      </form>}
      <p style={{fontSize:13,color:"#64748b",marginTop:22}}>New to VYTRON? <Link href="/signup" style={{color:"#4f46e5",fontWeight:700}}>Create a workspace</Link></p>
    </section>
  </main>;
}
