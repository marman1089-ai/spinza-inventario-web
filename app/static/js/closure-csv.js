(()=>{'use strict';document.querySelectorAll('[data-closure-csv]').forEach(form=>{
 const mode=form.querySelector('[data-csv-period]'),days=form.querySelector('[data-csv-days]'),months=form.querySelector('[data-csv-months]');
 function update(){const monthly=mode.value==='months';days.hidden=monthly;months.hidden=!monthly;for(const group of [days,months])group.querySelectorAll('input').forEach(input=>{input.disabled=group.hidden;input.required=!group.hidden;input.setCustomValidity('');});}
 mode.addEventListener('change',update);
 form.addEventListener('submit',event=>{const names=mode.value==='months'?['first_month','last_month']:['start','end'],first=form.elements[names[0]],last=form.elements[names[1]];last.setCustomValidity(first.value>last.value?'La fine del periodo deve seguire l’inizio.':'');if(!form.reportValidity())event.preventDefault();else window.SpinzaUIFinishLoading?.();});
 form.addEventListener('input',()=>{for(const input of form.querySelectorAll('input'))input.setCustomValidity('');});update();
});})();
