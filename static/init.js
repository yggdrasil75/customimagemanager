const VALID_PANES=['gallery','albums','review'];   // module tabs validate themselves via registerLeftTab
let _initialPane='gallery';

(function(){
  const p=new URLSearchParams(location.search);
  const pg=parseInt(p.get('page'),10);
  if(!isNaN(pg)&&pg>=0) currentPage=pg;
  if(p.has('q')) currentSearch=p.get('q');
  if(p.has('folder')) currentFolder=p.get('folder');
  const si=document.getElementById('search_input');
  if(si&&currentSearch) si.value=currentSearch;
  const tab=p.get('tab');
  if(tab&&VALID_PANES.includes(tab)) _initialPane=tab;
  else if(tab) window._pendingPane=tab;
})();

loadFolders();
loadImageAlbums();
window._pendingPaneHold=true;   // this first setPane must not cancel a pending ?tab=
setPane(_initialPane);
loadGallery();
window._pendingPaneHold=false;
refreshReviewCount();
_restorePendingPane();

function _tryPendingPane(final){
  const want=window._pendingPane;
  if(!want) return;
  const auth=(window.CIMAuth&&window.CIMAuth.ready)||Promise.resolve();
  auth.catch(()=>{}).then(()=>{
    if(window._pendingPane!==want) return;  // resolved, or the user picked a tab meanwhile
    const known=!!(window._leftTabs&&window._leftTabs[want]);
    if(!known&&!final) return;
    window._pendingPane=null;
    if(known) setPane(want);
    else syncUrl();                         // never registered: drop it from the URL
  });
}
window._tryPendingPane=_tryPendingPane;

function _restorePendingPane(){
  if(!window._pendingPane) return;
  _tryPendingPane(false);                   // already registered (CIM_MODULE_UI is inline)
  if(document.readyState==='complete') setTimeout(()=>_tryPendingPane(true),0);
  else window.addEventListener('load',()=>setTimeout(()=>_tryPendingPane(true),0),{once:true});
}

// -- Branding ----------------------------------------------------------------

function applyBranding(s){
  if(!s) return;
  const h1=document.getElementById('brand_name_h1');
  if(h1 && s.brand_name) h1.textContent=s.brand_name;
  if(s.brand_name) document.title=s.brand_name;
  const img=document.getElementById('brand_logo_img');
  if(img){
    if(s.brand_logo){ img.src=s.brand_logo; img.classList.remove('hidden'); }
    else img.classList.add('hidden');
  }
}

function _isBrandAdmin(){
  const u=(window.CIMAuth&&window.CIMAuth.user)||{};
  return !!(u.is_admin || (window.CIMFeatures && CIMFeatures.canWrite('branding')));
}

function gateBrandingSection(){
  const sec=document.getElementById('branding_section');
  if(!sec) return;
  const show=()=>{ sec.classList.toggle('hidden', !_isBrandAdmin()); };
  if(window.CIMAuth&&window.CIMAuth.ready){ window.CIMAuth.ready.then(show); }
  else show();
}

function clearBrandLogo(){
  _brandClearLogo=true;
  const bp=document.getElementById('cfg_brand_logo_preview');
  if(bp){ bp.src=''; bp.classList.add('hidden'); }
  const fi=document.getElementById('cfg_brand_logo_file');
  if(fi) fi.value='';
  const st=document.getElementById('cfg_brand_status');
  if(st) st.textContent=_t('settings.branding.logo_removed');
}

/** @brief Persist branding (multipart: name + optional logo file). Returns {ok} /
 *  {ok:false,error}. No-ops (ok:true) when the branding section isn't available
 *  to this user, so the unified Save can call it unconditionally.
 */
async function persistBranding(){
  const sec=document.getElementById('branding_section');
  if(!sec || sec.classList.contains('hidden')) return {ok:true};
  const nameEl=document.getElementById('cfg_brand_name');
  if(!nameEl) return {ok:true};
  const fd=new FormData();
  fd.append('brand_name', nameEl.value||'');
  if(_brandClearLogo) fd.append('clear_logo','1');
  const fi=document.getElementById('cfg_brand_logo_file');
  if(fi&&fi.files&&fi.files[0]) fd.append('logo', fi.files[0]);
  const headers={};
  if(window.CIMAuth&&window.CIMAuth.csrf) headers['X-CSRF-Token']=window.CIMAuth.csrf;
  try{
    const r=await fetch('/api/branding',{method:'POST',body:fd,headers});
    const d=await r.json().catch(()=>({}));
    if(!r.ok) return {ok:false, error:d.error||_t('settings.branding.save_failed')};
    _brandClearLogo=false;
    const st=document.getElementById('cfg_brand_status');
    if(st) st.textContent='';
    applyBranding(d);
    const bp=document.getElementById('cfg_brand_logo_preview');
    if(bp){ if(d.brand_logo){ bp.src=d.brand_logo; bp.classList.remove('hidden'); }
            else bp.classList.add('hidden'); }
    return {ok:true};
  }catch(e){ return {ok:false, error:_t('settings.branding.save_failed')}; }
}