/* Only shop coordinates are supplied by the server. Employee GPS never leaves the device. */
(function(root){
 'use strict';
 function distance(a,b){const r=Math.PI/180,dlat=(b.latitude-a.latitude)*r,dlon=(b.longitude-a.longitude)*r;
  const h=Math.sin(dlat/2)**2+Math.cos(a.latitude*r)*Math.cos(b.latitude*r)*Math.sin(dlon/2)**2;
  return 6371000*2*Math.atan2(Math.sqrt(h),Math.sqrt(Math.max(0,1-h)));}
 function locate(position,shops,selected){
  const c=position.coords;if(!c||!Number.isFinite(c.accuracy)||c.accuracy<0||c.accuracy>1000)return null;
  const choices=shops.map(s=>({...s,metres:distance(c,s)})).sort((a,b)=>a.metres-b.metres),nearest=choices[0];
  if(!nearest||nearest.store===selected)return null;
  // Do not identify a shop if the GPS uncertainty also covers another one.
  if(choices[1]&&choices[1].metres-nearest.metres<Math.max(40,2*c.accuracy))return null;
  return nearest;
 }
 async function check(form){
  const config=document.getElementById('closing-location-config');if(!config)return true;
  let shops;try{shops=JSON.parse(config.textContent);}catch(_){shops=[];}
  const selected=form.elements.store.value,label=form.dataset.storeLabel||selected;
  const fallback=()=>window.confirm('Non è stato possibile verificare la posizione. Stai pubblicando la chiusura per '+label+'. Confermi questo negozio?');
  if(!shops.length||!navigator.geolocation)return fallback();
  const status=document.getElementById('closing-location-status');if(status)status.textContent='Verifica del negozio in corso…';
  try{
   const position=await new Promise((resolve,reject)=>navigator.geolocation.getCurrentPosition(resolve,reject,{enableHighAccuracy:true,maximumAge:0,timeout:8000}));
   if(!Number.isFinite(position.coords.latitude)||!Number.isFinite(position.coords.longitude)||!Number.isFinite(position.coords.accuracy)||position.coords.accuracy<0||position.coords.accuracy>1000)return fallback();
   const other=locate(position,shops,selected);
   if(other)return window.confirm('La posizione rilevata è più vicina a '+other.label+', ma stai pubblicando la chiusura per '+label+'. Sei sicuro di volerla pubblicare in '+label+'? Premi Annulla per cambiare negozio.');
   const distances=shops.map(s=>distance(position.coords,s)).sort((a,b)=>a-b);
   if(distances[1]!==undefined&&distances[1]-distances[0]<Math.max(40,2*position.coords.accuracy))return fallback();
   if(!shops.some(s=>s.store===selected))return fallback();
   return true;
  }catch(_){return fallback();}finally{if(status)status.textContent='';}
 }
 if(typeof module!=='undefined'&&module.exports)module.exports={distance,locate};
 root.checkClosureLocation=check;
})(typeof window!=='undefined'?window:globalThis);
