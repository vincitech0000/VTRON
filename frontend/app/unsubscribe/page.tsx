"use client";
import {useEffect,useState} from "react";

const API=process.env.NEXT_PUBLIC_API_BASE_URL||"http://localhost:8000";

export default function UnsubscribePage(){
 const [token,setToken]=useState("");
 const [state,setState]=useState<"checking"|"ready"|"invalid"|"done"|"error">("checking");
 const [message,setMessage]=useState("Checking your unsubscribe link…");
 const [busy,setBusy]=useState(false);

 useEffect(()=>{
  const value=new URLSearchParams(window.location.search).get("token")||"";
  setToken(value);
  if(!value){setState("invalid");setMessage("This unsubscribe link is incomplete.");return;}
  let active=true;
  fetch(API+"/v1/campaign-unsubscribe/verify?token="+encodeURIComponent(value),{method:"GET",cache:"no-store"})
   .then(async response=>{
    const data=await response.json().catch(()=>({}));
    if(!response.ok)throw new Error(data.detail||"This unsubscribe link is invalid or expired.");
    if(active){setState("ready");setMessage("Confirm that you want to stop VYTRON campaign emails for this address.");}
   })
   .catch(error=>{if(active){setState("invalid");setMessage(error instanceof Error?error.message:"Could not verify unsubscribe link.");}});
  return ()=>{active=false;};
 },[]);

 async function unsubscribe(){
  if(!token||busy)return;
  setBusy(true);setMessage("");
  try{
   const response=await fetch(API+"/v1/campaign-unsubscribe?token="+encodeURIComponent(token),{
    method:"POST",
    headers:{"Content-Type":"application/x-www-form-urlencoded"},
    body:"List-Unsubscribe=One-Click",
    cache:"no-store",
   });
   if(!response.ok)throw new Error("The unsubscribe request could not be completed. Please try again.");
   setState("done");setMessage("You have been unsubscribed from VYTRON campaign emails. No further marketing Email campaigns will be sent to this address while consent remains withdrawn.");
  }catch(error){setState("error");setMessage(error instanceof Error?error.message:"Unsubscribe failed.");}
  finally{setBusy(false);}
 }

 return <main className="unsubscribe-page">
  <section className="unsubscribe-card">
   <p className="customer-eyebrow">EMAIL PREFERENCES</p>
   <h1>Unsubscribe from campaign emails</h1>
   <p role="status">{message}</p>
   {state==="ready"&&<button disabled={busy} onClick={()=>void unsubscribe()}>{busy?"Updating preferences…":"Confirm unsubscribe"}</button>}
   {state==="done"&&<p className="unsubscribe-success">Your preference has been updated.</p>}
  </section>
 </main>;
}
