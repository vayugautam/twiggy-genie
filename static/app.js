"use strict";
const $ = id => document.getElementById(id);
const node = (tag, text, cls="") => {
  const x=document.createElement(tag);
  x.className=cls;
  if(text!=null) x.textContent=text;
  return x;
};
let timer, profile, signup=false, tracking, busy=false, generation=0;
const tokenKey="twiggy-token";
function notice(error) {
  const t=$("toast");
  ($("modal").open ? $("modal") : document.body).append(t);
  t.textContent=error.message||error;
  t.hidden=false;
  clearTimeout(timer);
  timer=setTimeout(()=>t.hidden=true,4500);
}
function bind(el, fn, kind="click"){
  el.addEventListener(kind, async event=>{
    event.preventDefault();
    const button=event.submitter || el;
    button.disabled=true;
    try { await fn(event); }
    catch(e) { if(e.name!=="AbortError") notice(e); }
    finally {button.disabled=false;}
  });
}
function button(text, fn, cls="outline"){
  const b=node("button",text,cls);
  b.type="button";
  bind(b,fn);
  return b;
}
function row(...children){
  const r=node("div",null,"row");r.append(...children);return r;
}
async function api(path, body, method, onEvent, signal){
  const headers={"Content-Type":"application/json"};
  if(sessionStorage[tokenKey]) headers.Authorization="Bearer "+sessionStorage[tokenKey];
  if(onEvent) headers.Accept="text/event-stream";
  const res=await fetch("/api/"+path,{headers,signal,method:method||(body===undefined?"GET":"POST"),body:JSON.stringify(body)});
  if(!res.ok){
    const err=(await res.json().catch(()=>({}))).detail;
    if(res.status===401 && sessionStorage[tokenKey]) logout();
    if(err==="MULTIPLE_RESTAURANTS"||err==="CART_RESTAURANT_MISMATCH")
      throw Error("Your bag is from a different restaurant. Clear your bag before switching restaurants.");
    throw Error(Array.isArray(err)?err.map(i=>i.msg).join(", "):err?.message||err?.error||err||res.statusText);
  }
  if(!onEvent||!res.headers.get("content-type")?.includes("text/event-stream"))
    return res.status===204?null:res.json();
  const reader=res.body.pipeThrough(new TextDecoderStream()).getReader();
  let pending="", result;
  while(true){
    const {done,value}=await reader.read();
    if(done) break;
    pending+=value;
    const lines=pending.split("\n");
    pending=lines.pop();
    for(const line of lines){
      if(!line.startsWith("data:")) continue;
      const data=JSON.parse(line.slice(5));
      onEvent(data);
      if(data.result) result=data.result;
    }
  }
  return result;
}
function logout(){
  sessionStorage.removeItem(tokenKey);
  location.reload();
}
function modal(title){
  tracking?.abort();
  $("heading").textContent=title;
  const panel=$("panel");
  panel.replaceChildren();
  $("modal").showModal();
  $("modal").scrollTop=0;
  return panel;
}
$("modal").onclose=()=>tracking?.abort();
$("modal").addEventListener("click",event=>{
  if(event.target!==$("modal"))return;
  const bounds=$("modal").getBoundingClientRect();
  if(event.clientX<bounds.left||event.clientX>bounds.right||
     event.clientY<bounds.top||event.clientY>bounds.bottom)$("modal").close();
});
$("close").onclick=()=>$("modal").close();
const narrow=matchMedia("(max-width:820px)");
function drawer(open){
  if(!narrow.matches)open=false;
  $("bag").classList.toggle("open",open);
  $("shade").hidden=!open;
  document.querySelector(".conversation").inert=document.querySelector("header").inert=open;
  $("cartOpen").setAttribute("aria-expanded",String(open));
  if(open)$("bagClose").focus();
  else if(narrow.matches)$("cartOpen").focus();
}
$("cartOpen").onclick=()=>drawer(true);
$("bagClose").onclick=$("shade").onclick=()=>drawer(false);
narrow.onchange=()=>drawer(false);
document.addEventListener("keydown",e=>{
  if(e.key==="Escape"&&!$("modal").open&&!$("shade").hidden)drawer(false);
});
$("logout").onclick=logout;
$("switchAuth").onclick=()=>{
  signup=!signup;
  $("title").textContent=signup?"Create an account":"Welcome back";
  $("switchAuth").textContent=signup?"Already registered? Sign in":"Create an account";
  $("authButton").textContent=signup?"Sign up →":"Sign in →";
  $("login").elements.password.autocomplete=signup?"new-password":"current-password";
};
bind($("login"),async()=>{
  const data=Object.fromEntries(new FormData($("login")));
  const result=await api("auth/"+(signup?"signup":"login"),data);
  $("login").reset();
  await start(result.token,signup);
},"submit");
bind($("guest"),async()=>start((await api("eval/token",{})).token));
const diets={veg:"Vegetarian",nonveg:"Non-veg",jain:"Jain",eggetarian:"Eggetarian"};
function chevron(){
  const svg=document.createElementNS("http://www.w3.org/2000/svg","svg");
  svg.setAttribute("viewBox","0 0 16 16");
  svg.setAttribute("width","14");
  svg.setAttribute("height","14");
  svg.setAttribute("fill","none");
  svg.setAttribute("aria-hidden","true");
  const path=document.createElementNS("http://www.w3.org/2000/svg","path");
  path.setAttribute("d","M4 6l4 4 4-4");
  path.setAttribute("stroke","currentColor");
  path.setAttribute("stroke-width","1.75");
  path.setAttribute("stroke-linecap","round");
  path.setAttribute("stroke-linejoin","round");
  svg.append(path);
  return svg;
}
function showProfile(){
  $("city").replaceChildren(node("span",profile.city),chevron());
  $("edit").textContent=diets[profile.diet]+" · ₹"+profile.budget+" ✎";
  $("prefs").textContent=profile.allergens.length?"Avoiding "+profile.allergens.join(", ")+" ✎":"Edit preferences";
}
async function start(token,onboard=false){
  sessionStorage[tokenKey]=token;
  profile=await api("profile");
  showProfile();
  $("nav").hidden=$("workspace").hidden=false;
  $("demoTag").hidden=$("welcome").hidden=true;
  $("picks").textContent="Finding dishes for you…";
  if(onboard) preferences();
  await refresh();
  for(const order of (await api("orders")).orders.reverse()){
    if(!finished(order))watch(order,true);
  }
}
function preferences(){
  const form=node("form",null,"pref-form");

  const topGrid=node("div",null,"pref-grid");
  const cityLabel=node("label","Delivery city");
  const citySelect=node("select");
  citySelect.name="city";
  for(const c of ["Bengaluru","Mumbai","Delhi","Hyderabad","Chennai","Pune"]){
    citySelect.add(new Option(c,c));
  }
  citySelect.value=profile.city??"Bengaluru";
  cityLabel.append(citySelect);

  const budgetLabel=node("label","Budget per order");
  const budgetWrap=node("div",null,"currency-wrap");
  budgetWrap.append(node("span","₹"));
  const budgetInput=node("input");
  budgetInput.name="budget";
  budgetInput.type="number";
  budgetInput.required=true;
  budgetInput.min=1;
  budgetInput.placeholder="500";
  budgetInput.value=profile.budget??500;
  budgetWrap.append(budgetInput);
  budgetLabel.append(budgetWrap);

  const presets=node("div",null,"budget-presets");
  const presetButtons=[];
  const syncPresets=()=>{
    const current=Number(budgetInput.value);
    presetButtons.forEach(b=>b.setAttribute("aria-pressed",String(Number(b.dataset.amount)===current)));
  };
  for(const amt of [300,500,1000,2000]){
    const chip=button("₹"+amt.toLocaleString("en-IN"),()=>{
      budgetInput.value=amt;
      syncPresets();
    },"preset-chip");
    chip.dataset.amount=String(amt);
    presetButtons.push(chip);
    presets.append(chip);
  }
  budgetInput.addEventListener("input",syncPresets);
  syncPresets();
  topGrid.append(cityLabel,budgetLabel,presets);
  form.append(topGrid);

  const addressLabel=node("label","Delivery address");
  const addressInput=node("input");
  addressInput.name="address";
  addressInput.placeholder="Flat, street and neighbourhood";
  addressInput.autocomplete="street-address";
  addressInput.value=profile.address??"";
  addressLabel.append(node("span"," (optional)","hint"),addressInput,node("small","Without an address, estimates use the city centre.","hint"));
  form.append(addressLabel);

  const dietSet=node("fieldset",null,"pref-section");
  dietSet.append(node("legend","Dietary preference"));
  const dietGrid=node("div",null,"diet-grid");
  const dietMeta=[
    ["veg","Vegetarian","No meat or egg"],
    ["jain","Jain","Jain-friendly dishes"],
    ["eggetarian","Eggetarian","Includes eggs"],
    ["nonveg","Non-veg","Includes meat"]
  ];
  const dietCards=[];
  const syncDiet=()=>{
    dietCards.forEach(({card,radio})=>card.classList.toggle("selected",radio.checked));
  };
  for(const [val,title,desc] of dietMeta){
    const card=node("label",null,"diet-card");
    const radio=node("input");
    radio.type="radio";
    radio.name="diet";
    radio.value=val;
    radio.checked=(profile.diet||"veg")===val;
    radio.addEventListener("change",syncDiet);
    card.append(radio,node("strong",title),node("small",desc));
    dietCards.push({card,radio});
    dietGrid.append(card);
  }
  syncDiet();
  dietSet.append(dietGrid);
  form.append(dietSet);

  const allergenSet=node("fieldset",null,"pref-section");
  const allergenLegend=node("legend","Allergens to avoid");
  allergenSet.append(allergenLegend);
  const allergenGrid=node("div",null,"allergen-grid");
  const allergenLabels={
    peanut:"Peanut",tree_nut:"Tree nut",egg:"Egg",
    dairy:"Dairy",gluten:"Gluten",soy:"Soy",shellfish:"Shellfish"
  };
  for(const a of ["peanut","tree_nut","egg","dairy","gluten","soy","shellfish"]){
    const chip=node("label",null,"allergen-chip");
    const check=node("input");
    check.type="checkbox";
    check.name="allergens";
    check.value=a;
    check.checked=profile.allergens.includes(a);
    const syncChip=()=>chip.classList.toggle("selected",check.checked);
    check.addEventListener("change",syncChip);
    syncChip();
    chip.append(check,node("span",allergenLabels[a]));
    allergenGrid.append(chip);
  }
  allergenSet.append(allergenGrid,node("small","Genie excludes dishes marked with these allergens.","hint"));
  form.append(allergenSet);

  const actions=node("div",null,"modal-actions");
  const cancelBtn=button("Cancel",()=>$("modal").close(),"outline");
  const saveBtn=node("button","Save preferences","primary");
  actions.append(cancelBtn,saveBtn);
  form.append(actions);

  modal("Your preferences").append(form);
  bind(form,async()=>{
    const prevCity=profile.city;
    const data=new FormData(form);
    profile=await api("profile",{...Object.fromEntries(data),budget:Number(data.get("budget")),allergens:data.getAll("allergens")},"PATCH");
    invalidate();showProfile();$("modal").close();await refresh();notice("Preferences updated");
    if(prevCity&&profile.city!==prevCity&&$("feed").querySelector(".mine,.bot")){
      $("feed").append(node("div","City changed from "+prevCity+" to "+profile.city+" — replies above are from "+prevCity,"city-note"));
      scroll();
    }
  },"submit");
}
$("edit").onclick=$("city").onclick=$("prefs").onclick=preferences;
function invalidate(){
  document.querySelectorAll(".consent").forEach(b=>b.remove());
}
function tiles(box,items,swapQuantity=0){
  box.replaceChildren();
  if(!items.length)box.append(node("p","No more matches within your budget and preferences."));
  for(const d of items){
    const card=node("article",null,"tile");
    const action=swapQuantity?"Replace × "+swapQuantity:"Add +";
    const add=button(action,()=>{
      if($("modal").open)$("modal").close();
      return ask((swapQuantity?"swap in ":"add ")+(d.id||d.dish_id),action+" "+d.name);
    });
    add.setAttribute("aria-label",action+" "+d.name);
    card.append(row(node("span",d.reason||d.cuisine,"badge"),node("span","★ "+d.rating,"stars")),
      node("h3",d.name),node("div",d.restaurant_name,"meta"),
      node("div",[diets[d.veg_type]||d.veg_type,d.eta_minutes+" min","Spice "+d.spice_level+"/5"].join(" · "),"meta"));
    if(d.allergens?.length)card.append(node("div","Contains "+d.allergens.join(", ").replaceAll("_"," "),"allergy"));
    card.append(row(node("strong","₹"+d.price*(swapQuantity||1)),add));
    box.append(card);
  }
}
async function picks(box){
  const current=generation;
  try{
    const data=await api("recommendations?mealtime=true");
    if(current===generation&&box===$("picks"))$("meal").textContent=data.meal+" picks";
    if(current===generation)tiles(box,data.items);
    else if(box.isConnected&&!box.closest("[hidden]"))return picks(box);
  }catch{
    if(current===generation)box.replaceChildren(button("Retry recommendations",()=>picks(box)));
  }
}
bind($("more"),()=>{
  const box=node("div",null,"tiles");
  modal("Picked for you").append(box);
  return picks(box);
});
bind($("usual"),async()=>{
  const panel=modal("Your usual");
  const data=await api("recommendations");
  const usual=data.items.filter(d=>d.reason==="Order again");
  if(!usual.length)panel.append(node("p","No past favourites fit this bag yet. Here are some picks that match your preferences."));
  const box=node("div",null,"tiles");
  panel.append(box);
  tiles(box,usual.length?usual:data.items);
});
function dish(d, controls=false){
  const id=d.dish_id||d.id;
  const x=node("div",null,"item");
  x.append(row(node("b",d.name),node("span","₹"+d.price*(d.quantity||1))));
  const meta=[d.restaurant_name,d.veg_type,d.eta_minutes&&d.eta_minutes+" min",d.allergens?.length?d.allergens.join(", "):""];
  x.append(node("small",meta.filter(Boolean).join(" · ")));
  if(controls){
    const change=async q=>{
      await api("cart/items/"+encodeURIComponent(id),q?{quantity:q}:undefined,q?"PATCH":"DELETE");
      invalidate();await refresh();
    };
    const less=button(d.quantity===1?"Remove":"−",()=>change(d.quantity-1));
    const more=button("+",()=>change(d.quantity+1));
    less.setAttribute("aria-label",(d.quantity===1?"Remove ":"Decrease quantity of ")+d.name);
    more.setAttribute("aria-label","Increase quantity of "+d.name);
    x.append(row(less,node("b",d.quantity),more));
  }else if(d.quantity) x.append("× "+d.quantity);
  else x.append(button("Add +",async()=>{
    await api("cart/items",{dish_id:id,quantity:1});
    invalidate();await refresh();notice("Added to bag");
  }));
  return x;
}
function summary(container,c,edit=false){
  for(const item of c.items) container.append(dish(item,edit));
  container.append(row(node("b","Total"),node("b","₹"+c.total)));
  if(c.eta_minutes) container.append(node("small","Estimated delivery · "+c.eta_minutes+" min"));
}
async function refresh(){
  const n=++generation, cart=await api("cart");
  if(n!==generation)return;
  bagVersion=cart.version;
  if(!cart.sharing_until)endWatch();
  else if(!groupTimer)watchGroup(cart.sharing_until);
  if(!$("intro").hidden)picks($("picks"));
  const box=$("contents");box.replaceChildren();
  const count=cart.items.reduce((n,item)=>n+item.quantity,0);
  $("count").textContent=count;
  $("cartOpen").textContent=count?"View bag · "+count+" · ₹"+cart.total:"Your bag · Empty";
  if(!count){
    const empty=node("div",null,"empty");
    empty.innerHTML='<svg viewBox="0 0 120 120" aria-hidden="true"><circle cx="60" cy="60" r="56" fill="#fdf0dd"/><g stroke="#125743" stroke-width="3" stroke-linejoin="round" fill="#cee7d4"><path d="M33 40h53l6 51H27Z"/><path d="M47 46V32a13 13 0 0 1 26 0v14M52 69q8 10 16 0" fill="none"/></g><circle cx="47" cy="61" r="2.5"/><circle cx="73" cy="61" r="2.5"/><path fill="#ee642b" d="m95 14 3 10 10 3-10 3-3 10-3-10-10-3 10-3Z"/></svg>';
    empty.append(node("h3","Your bag is empty"),node("p","Ask Genie for ideas or pick a dish from a menu."),button("Explore menus",menus));
    box.append(empty);
    return;
  }
  summary(box,cart,true);
  const limit=Math.min(profile.budget,cart.constraints?.budget??Infinity);
  box.append(node("p","₹"+(limit-cart.total)+" left in your budget","meta"));
  box.append(node("hr"),row(button("Clear",async()=>{
    await api("cart",undefined,"DELETE");invalidate();await refresh();
  }),button("Review order",async()=>preview(await api("orders/preview",{})),"primary")));
}
function preview(order){
  const panel=modal(order.extra_confirmation_required?"Confirm high-value order":"Review your order");
  if(order.extra_confirmation_required){
    panel.append(node("div","Orders above ₹2,000 require a second confirmation before checkout.","review-warn"));
  }
  summary(panel,order);
  const delivery=profile.address
    ? "Delivery address · "+profile.address
    : "City-level simulated delivery · "+profile.city+" (no street address set)";
  panel.append(node("div",delivery,"review-note"));
  const actions=node("div",null,"modal-actions");
  actions.append(button("Edit order",()=>$("modal").close(),"outline"),button("Confirm ₹"+order.total,async()=>{
    const result=await api("orders/place",{confirmation_id:order.confirmation_id});
    if(result.confirmation_id&&!result.order_id)return preview(result);
    invalidate();$("modal").close();drawer(false);watch(result);await refresh();
  },"primary"));
  panel.append(actions);
}
async function menus(){
  const panel=modal("Menus in "+profile.city);
  const [allPlaces,cart]=await Promise.all([api("restaurants"),api("cart")]);
  const cartRestaurant=cart.items[0]?.restaurant_id;
  const places=cartRestaurant
    ? allPlaces.filter(place=>place.id===cartRestaurant)
    : allPlaces;
  if(cartRestaurant){
    const name=cart.items[0].restaurant_name||"this restaurant";
    panel.append(node("p",`Your bag is from ${name}. Clear your bag to browse other restaurants.`));
  }
  if(!places.length)panel.append("No open restaurants.");
  for(const place of places){
    const x=node("div",null,"item");
    x.append(row(node("b",place.name),button("Menu →",async()=>{
      const items=await api("restaurants/"+place.id+"/menu");
      const page=modal(place.name);
      page.append(button("← All menus",menus));
      if(!items.length)page.append(node("p","No options match your preferences."));
      items.forEach(d=>page.append(dish(d)));
    })),node("small",place.cuisine+" · ★ "+place.rating));
    panel.append(x);
  }
}
bind($("browse"),menus);
async function orders(){
  const panel=modal("Your orders");
  const result=await api("orders");
  if(!result.orders.length) panel.append(node("p","No orders yet."));
  for(const order of result.orders){
    const x=node("div",null,"item");
    x.append(row(node("b",order.status.replaceAll("_"," ")),button("Track →",()=>track(order.order_id))),
      node("small",order.items.map(d=>d.quantity+" × "+d.name).join(", ")+" · ₹"+order.total));
    panel.append(x);
  }
}
bind($("orders"),orders);
async function track(id){
  const panel=modal("Order tracking");
  const path="orders/"+encodeURIComponent(id);
  const status=node("h3"), cancel=button("Cancel order",async()=>{
    if(confirm("Cancel this order?")){
      watch(await api(path+"/cancel",{}));await orders();
    }
  });
  const current=await api(path);
  panel.append(button("← All orders",orders),status,node("small",id));
  summary(panel,current);panel.append(cancel);
  function update(order){
    status.textContent=order.status.replaceAll("_"," ");
    cancel.hidden=!["ACCEPTED","PLACED"].includes(order.status);
  }
  update(current);
  if(["CANCELLED","DELIVERED"].includes(current.status)){
    panel.append(button("Add to bag again",async()=>{
      const cart=await api("cart");
      if(cart.items.length)throw Error("Empty your bag before reordering.");
      let added=0;
      try{
        for(const d of current.items){
          await api("cart/items",{dish_id:d.dish_id||d.id,quantity:d.quantity});
          added++;
        }
      }catch(error){
        throw Error(added+" of "+current.items.length+" items added. "+error.message);
      }finally{
        invalidate();await refresh();
      }
      $("modal").close();drawer(true);
    },"primary"));
  }
  if(!["CANCELLED","DELIVERED"].includes(current.status)&&$("modal").open){
    tracking=new AbortController();
    await api(path+"/stream",undefined,"GET",update,tracking.signal);
  }
}
const trackers=new Map();
const phases=["PLACED","ACCEPTED","PREPARING","OUT_FOR_DELIVERY","DELIVERED"];
const phaseText=["Order placed","Restaurant accepted","Preparing your meal","Out for delivery","Delivered"];
function finished(order){return ["CANCELLED","DELIVERED"].includes(order.status);}
function watch(order,fromStart=false){
  const id=order.order_id;
  if(trackers.has(id))return trackers.get(id)(order);
  const path="orders/"+encodeURIComponent(id);
  const card=node("section",null,"tracker"), status=node("h3"), stages=node("div",null,"stages");
  const live=node("small"), cancel=button("Cancel order",async()=>{
    if(confirm("Cancel this order?"))update(await api(path+"/cancel",{}));
  });
  const summaryLine=node("div",order.items.map(d=>d.quantity+" × "+d.name).join(", ")+" · ₹"+order.total);
  const detailsBtn=button("Details",()=>track(id));
  card.append(row(status,live),stages,summaryLine,row(detailsBtn,cancel));
  const hasChat=Boolean($("feed").querySelector(".mine,.bot"));
  if(!fromStart||hasChat)$("intro").hidden=true;
  $("feed").append(card);
  if(!fromStart||hasChat)scroll();
  const controller=new AbortController();
  function update(current){
    if(controller.signal.aborted)return;
    const phase=phases.indexOf(current.status);
    const done=finished(current);
    card.classList.toggle("settled",done);
    status.textContent=phaseText[phase]||"Order cancelled";
    stages.hidden=done||phase<0;
    stages.replaceChildren(...phases.map((_,i)=>node("span",null,i<=phase?"done":"")));
    cancel.hidden=phase<0||phase>1;
    live.textContent=done?"Complete":"● Live";
    if(done) controller.abort();
  }
  trackers.set(id,update);
  update(order);
  async function subscribe(){
    while(!controller.signal.aborted){
      try{await api(path+"/stream",undefined,"GET",update,controller.signal);}
      catch{if(controller.signal.aborted)return;}
      if(controller.signal.aborted)return;
      live.textContent="Reconnecting…";
      await new Promise(resolve=>setTimeout(resolve,3000));
    }
  }
  subscribe();
}
function scroll(){
  $("feed").scrollTop=$("feed").scrollHeight;
}
function traceView(){
  const details=node("details",null,"trace"), title=node("summary");
  details.open=details.hidden=true;
  details.append(title);
  const steps=new Map();
  function update(event){
    const {step,tool,ok,ms}=event;
    details.hidden=false;
    if(!steps.has(step)){
      const label=node("strong",tool.replaceAll("_"," "));
      const state=node("span");
      details.append(row(label,state));
      steps.set(step,state);
    }
    const state=steps.get(step), pending=event.type==="tool_start";
    state.className=pending?"running":ok?"":"failed";
    state.textContent=pending?"Running":(ok?"✓ ":"Failed · ")+ms+" ms";
    title.textContent=pending?"Using "+tool.replaceAll("_"," ")+"…":
      steps.size+" tool call"+(steps.size===1?"":"s")+(details.querySelector(".failed")?" · Check failed step":"");
  }
  return {details,update};
}
const issueCards={
  BUDGET_EXCEEDED:["Budget check","₹","Let's find something that fits your budget.","Show me a cheaper option within my budget"],
  SPICE_MISMATCH:["Spice check","✹","I'll look for a dish that matches your spice preference.","Find a dish that matches my spice preference"],
  ALLERGEN_CONFLICT:["Allergen check","♡","That ingredient conflicts with what you asked us to avoid.","Find another dish without my allergens"],
  DIET_VIOLATION:["Diet check","◉","I'll keep your dietary preference in place.","Find another dish that matches my diet"],
  RESTAURANT_CLOSED:["Restaurant closed","◷","This kitchen isn't taking orders right now.","Find another open restaurant"],
  ETA_EXCEEDED:["Delivery time check","↗","Let's look for a dish that can arrive sooner.","Find a quicker option"],
  MULTIPLE_RESTAURANTS:["One restaurant per bag","＋","Your bag already has food from another restaurant.","Show dishes from my bag's restaurant"],
  CART_RESTAURANT_MISMATCH:["One restaurant per bag","＋","Your bag already has food from another restaurant.","Show dishes from my bag's restaurant"]
};
function showIssue(bubble,reply,code){
  const info=issueCards[code];
  if(!info)return;
  reply.hidden=true;
  const card=node("section",null,"issue-card issue-"+code.toLowerCase().replaceAll("_","-"));
  const icon=node("div",info[1],"issue-icon");
  icon.setAttribute("aria-hidden","true");
  const copy=node("div",null,"issue-copy");
  copy.append(node("strong",info[0]),node("p",reply.textContent||info[2]));
  const action=code==="BUDGET_EXCEEDED"?"Find cheaper options":"Try another";
  card.append(icon,copy,button(action,()=>ask(info[3]),"issue-action"));
  card.setAttribute("role","status");
  card.setAttribute("aria-label",info[0]+". "+(reply.textContent||info[2]));
  bubble.append(card);
}
async function ask(message,caption=message){
  if(busy)return notice("Wait for Genie to finish this turn.");
  if(!message.trim())return;
  busy=true;
  if(message===$("message").value.trim())$("message").value="";
  $("send").disabled=true;
  $("intro").hidden=true;
  if(!$("shade").hidden)drawer(false);
  invalidate();
  const bubble=node("div",null,"bot"), reply=node("div","Checking…","answer");
  const trace=traceView();
  bubble.append(node("div","✦ Genie","signature"),trace.details,reply);
  $("feed").append(node("div",caption,"mine"),bubble);
  scroll();
  let text="";
  try{
    const result=await api("chat",{message},"POST",event=>{
      if(event.type==="error")throw Error(event.error);
      if(event.type==="tool_start"||event.type==="tool_complete")trace.update(event);
      if(event.delta){text+=event.delta;reply.textContent=text;}
      scroll();
    });
    if(!result)throw Error("Connection closed. Check your bag and orders before retrying.");
    reply.textContent=result.reply;
    if(result.issue)showIssue(bubble,reply,result.issue);
    const data=result.data||{};
    if(result.confirm){
      const review=node("div",null,"review");
      review.append(node("strong",profile.address||"Simulated delivery in "+profile.city),
        button("Confirm ₹"+data.total,()=>ask("yes"),"primary consent"));
      bubble.append(review);
    }
    if(data.order_id&&data.status)watch(data);
    const options=(data.items||[]).filter(d=>!d.quantity&&d.name&&(d.id||d.dish_id));
    if(options.length){
      reply.textContent=result.reply.split("\n").filter(line=>!/^D\d+ · /.test(line)).join("\n");
      const list=node("div",null,"tiles");
      tiles(list,options.slice(0,5),data.swap_quantity);
      bubble.append(list);
    }
    if("speechSynthesis" in window){
      bubble.append(button("Listen",()=>{
        speechSynthesis.cancel();
        speechSynthesis.speak(new SpeechSynthesisUtterance(result.reply));
      },""));
    }
  }catch(error){
    reply.textContent=error.message;
    trace.details.querySelectorAll(".running").forEach(el=>{
      el.className="failed";el.textContent="Interrupted";
      trace.details.firstChild.textContent="Connection interrupted";
    });
  }finally{
    busy=false;$("send").disabled=false;
    scroll();
    if(bubble.querySelector(".tiles"))bubble.scrollIntoView({block:"start"});
    await refresh();
  }
}
bind($("composer"),()=>ask($("message").value.trim()),"submit");
$("message").onkeydown=e=>{
  if(e.key==="Enter"&&!e.shiftKey&&!e.isComposing){
    e.preventDefault();
    if(!busy)$("composer").requestSubmit();
  }
};
for(const phrase of ["Spicy under ₹300","Kuch meetha dikhao","Dinner without dairy"]){
  $("suggest").append(button(phrase,()=>ask(phrase)));
}
const foodScenes=[
  ["Biryani","/static/images/biryani.jpg","biryani"],
  ["North Indian","/static/images/north-indian.jpg","north indian"],
  ["South Indian","/static/images/south-indian.jpg","south indian"],
  ["Desserts","/static/images/desserts.jpg","dessert"]
];
for(const [label,src,query] of foodScenes){
  const card=button("",()=>ask(query,"Explore "+label),"food-scene");
  const image=node("img");image.src=src;image.alt="";image.loading="lazy";
  card.append(image,node("span",label));
  $("cuisineRail").append(card);
}
const Recognition=window.SpeechRecognition||window.webkitSpeechRecognition;
if(Recognition){
  const mic=$("voice"), recognition=new Recognition();
  mic.hidden=false;
  recognition.lang="en-IN";
  mic.onclick=()=>{
    try{ recognition.start();mic.textContent="Listening…";mic.disabled=true; }
    catch(error){ notice(error); }
  };
  recognition.onresult=e=>{
    $("message").value=e.results[0][0].transcript;
    $("message").focus();
  };
  recognition.onerror=e=>notice(e.error==="not-allowed"?"Allow microphone access to dictate.":
    "Dictation couldn’t connect. Try your keyboard’s microphone or type your order.");
  recognition.onend=()=>{mic.textContent="Dictate";mic.disabled=false;};
}


let bagVersion, groupTimer;
function endWatch(){
  clearInterval(groupTimer);
  groupTimer=null;
  $("share").textContent="Start a group order";
}
function watchGroup(expires){
  endWatch();
  $("share").textContent="Manage group order";
  groupTimer=setInterval(async()=>{
    if(Date.now()>=expires*1000)return endWatch();
    if(document.hidden||busy)return;
    try{
      const current=await api("cart");
      if(!current.sharing_until)endWatch();
      if(current.version!==bagVersion){
        invalidate();
        await refresh();
        notice("Bag updated. Review the new total before confirming.");
      }
    }catch{endWatch();}
  },6000);
}
bind($("share"),async()=>{
  const panel=modal("Group order");
  if(!$("count").textContent || $("count").textContent==="0"){
    panel.append(node("p","Add the first dish to choose a restaurant. Then invite friends to add their picks."),
      button("Choose a restaurant",menus,"primary"));
    return;
  }
  panel.append(node("p","Anyone with the link can see this bag and add dishes for 15 minutes. Your food rules and budget apply. Only you can check out."));
  const link=node("input");
  link.readOnly=true;
  link.setAttribute("aria-label","Group invitation link");
  link.hidden=true;
  const copy=button("Copy link",async()=>{
    link.select();
    await navigator.clipboard.writeText(link.value);
    notice("Link copied");
  },"primary");
  copy.hidden=true;
  const stop=button("Stop sharing",async()=>{
    await api("group",undefined,"DELETE");
    endWatch();$("modal").close();notice("Link closed");
  });
  stop.hidden=!groupTimer;
  const create=button(groupTimer?"Replace old link":"Create invite link",async()=>{
    const invite=await api("group",{});
    link.value=location.origin+"/#join="+invite.key;
    watchGroup(invite.expires);
    link.hidden=copy.hidden=stop.hidden=false;
    create.hidden=true;
    link.select();
  },"primary");
  panel.append(link,row(create,copy,stop));
});

async function joinParty(key,dish_id){
  const page=$("party");
  const bag=await api("group/join",{key,dish_id});
  const list=node("div",null,"tiles");
  page.replaceChildren(node("h1",bag.restaurant),node("p","Group order · The host reviews and places the order."),
    row(node("h2","Shared bag"),node("strong","₹"+bag.total)));
  for(const d of bag.items)page.append(row(node("span",d.quantity+" × "+d.name),node("b","₹"+d.price*d.quantity)));
  page.append(row(node("h2","Add your pick"),button("Refresh",()=>joinParty(key))),list);
  for(const d of bag.menu){
    const tile=node("article",null,"tile");
    tile.append(node("h3",d.name),node("small",d.veg_type+" · Spice "+d.spice_level+"/5"),
      node("small",d.allergens.length?"Contains "+d.allergens.join(", "):"No listed allergens"),
      row(node("b","₹"+d.price),button("Add +",async()=>{
        await joinParty(key,d.id);
        notice(d.name+" added");
      })));
    list.append(tile);
  }
  if(!bag.menu.length)list.append(node("p","No more dishes fit the host’s budget and preferences."));
}
const invitation=new URLSearchParams(location.hash.slice(1)).get("join");
if(invitation){
  $("welcome").hidden=true;
  $("party").hidden=false;
  $("party").textContent="Opening group order…";
  joinParty(invitation).catch(()=>$("party").textContent="This invite is unavailable. Ask the host for a fresh link.");
}else if(sessionStorage[tokenKey])start(sessionStorage[tokenKey]).catch(notice);
