(()=>{'use strict';document.querySelectorAll('[data-location-here]').forEach(button=>button.addEventListener('click',()=>{
 const form=button.closest('form'),message=form.querySelector('[data-location-message]');
 if(!navigator.geolocation){message.textContent='Posizione non disponibile su questo dispositivo.';return;}
 button.disabled=true;message.textContent='Attendi la posizione del negozio…';
 navigator.geolocation.getCurrentPosition(position=>{
  button.disabled=false;
  if(position.coords.accuracy>80){message.textContent='Posizione poco precisa. Riprova vicino all’ingresso o inserisci le coordinate dalla mappa.';return;}
  form.elements.latitude.value=position.coords.latitude;form.elements.longitude.value=position.coords.longitude;
  message.textContent='Coordinate rilevate. Premi Salva posizione negozio per confermare.';
 },()=>{button.disabled=false;message.textContent='Posizione non disponibile. Consenti l’accesso oppure inserisci le coordinate dalla mappa.';},{enableHighAccuracy:true,maximumAge:0,timeout:12000});
}));})();
