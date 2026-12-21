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
$("cartOpen").onclick=()=>$("bag").classList.toggle("open");
$("bagClose").onclick=()=>$("bag").classList.remove("open");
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
bind($("guest"),async()=>start((await api("eval/token",{})).token,true));
function showProfile(){
  $("city").textContent=profile.city+" ⌄";
  $("prefs").textContent=profile.diet+" · ₹"+profile.budget+" · Edit preferences";
}
async function start(token,onboard=false){
  sessionStorage[tokenKey]=token;
  profile=await api("profile");
  showProfile();
  $("nav").hidden=$("workspace").hidden=false;
  $("welcome").hidden=true;
  if(onboard) preferences();
  await refresh();
}
function preferences(){
  const form=node("form");
  function field(key,title,choices){
    const label=node("label",title);
    const el=node(choices?"select":"input");
    if(choices) choices.forEach(v=>el.add(new Option(v,v)));
    el.name=key;
    if(key==="budget"){el.type="number";el.required=true;el.min=1;}
    el.value=profile[key]??"";
    label.append(el);form.append(label);
  }
  field("city","City",["Bengaluru","Mumbai","Delhi","Hyderabad","Chennai","Pune"]);
  field("address","Delivery address (optional; blank uses city-level simulated delivery)");
  field("diet","Diet",["veg","jain","eggetarian","nonveg"]);
  field("budget","Budget in ₹");
  const box=node("fieldset");
  box.append(node("legend","Allergens to avoid"));
  for(const a of ["peanut","tree_nut","egg","dairy","gluten","soy","shellfish"]){
    const check=node("input"), label=node("label");
    check.type="checkbox";check.name="allergens";check.value=a;
    check.checked=profile.allergens.includes(a);
    label.append(check,a.replace("_"," "));box.append(label);
  }
  form.append(box,node("button","Save preferences","primary"));
  modal("Your preferences").append(form);
  bind(form,async()=>{
    const data=new FormData(form);
    profile=await api("profile",{...Object.fromEntries(data),budget:Number(data.get("budget")),allergens:data.getAll("allergens")},"PATCH");
    showProfile();$("modal").close();await refresh();
  },"submit");
}
$("city").onclick=$("prefs").onclick=preferences;
function dish(d, controls=false){
  const id=d.dish_id||d.id;
  const x=node("div",null,"item");
  x.append(row(node("b",d.name),node("span","₹"+d.price)));
  const meta=[d.restaurant_name,d.veg_type,d.eta_minutes&&d.eta_minutes+" min",d.allergens?.length?d.allergens.join(", "):""];
  x.append(node("small",meta.filter(Boolean).join(" · ")));
  if(controls){
    const change=async q=>{
      await api("cart/items/"+encodeURIComponent(id),q?{quantity:q}:undefined,q?"PATCH":"DELETE");
      await refresh();
    };
    x.append(row(button(d.quantity===1?"Remove":"−",()=>change(d.quantity-1)),node("b",d.quantity),button("+",()=>change(d.quantity+1))));
  }else if(d.quantity) x.append("× "+d.quantity);
  else x.append(button("Add +",async()=>{
    await api("cart/items",{dish_id:id,quantity:1});
    await refresh();notice("Added to bag");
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
  const box=$("contents");box.replaceChildren();
  const count=cart.items.reduce((n,item)=>n+item.quantity,0);
  $("cartOpen").textContent="Bag "+count;
  if(!count){
    box.append(node("p","Your bag is empty. Ask Genie for ideas or pick a dish from a menu."),button("Explore menus",menus));
    return;
  }
  summary(box,cart,true);
  box.append(node("hr"),row(button("Clear",async()=>{
    await api("cart",undefined,"DELETE");await refresh();
  }),button("Review order",async()=>preview(await api("orders/preview",{})),"primary")));
}
function preview(order){
  const panel=modal(order.extra_confirmation_required?"Confirm high-value order":"Review your order");
  summary(panel,order);
  const delivery=profile.address
    ? "Delivery address · "+profile.address
    : "City-level simulated delivery · "+profile.city+" (no street address set)";
  panel.append(node("p",delivery),button("Confirm ₹"+order.total,async()=>{
    const result=await api("orders/place",{confirmation_id:order.confirmation_id});
    if(result.confirmation_id&&!result.order_id)return preview(result);
    await refresh();await track(result.order_id);
  },"primary"));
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
      await api(path+"/cancel",{});await orders();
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
        await refresh();
      }
      $("modal").close();$("bag").classList.add("open");
    },"primary"));
  }
  if(!["CANCELLED","DELIVERED"].includes(current.status)&&$("modal").open){
    tracking=new AbortController();
    await api(path+"/stream",undefined,"GET",update,tracking.signal);
  }
}
if(sessionStorage[tokenKey]) start(sessionStorage[tokenKey]).catch(notice);

function scroll(){
  $("feed").scrollTop=$("feed").scrollHeight;
}
async function ask(message){
  if(busy || !message.trim())return;
  busy=true;
  $("message").value="";
  $("send").disabled=true;
  $("intro").hidden=true;
  $("bag").classList.remove("open");
  document.querySelectorAll(".consent").forEach(b=>b.remove());
  const bubble=node("div",null,"bot"), reply=node("div","Checking…");
  bubble.append(reply);
  $("feed").append(node("div",message,"mine"),bubble);
  scroll();
  let text="";
  try{
    const result=await api("chat",{message},"POST",event=>{
      if(event.delta){ text+=event.delta; reply.textContent=text; scroll(); }
    });
    if(!result)throw Error("Connection closed. Check your bag and orders before retrying.");
    reply.textContent=result.reply;
    if(result.trace?.length){
      const details=node("details");
      details.append(node("summary",result.trace.length+" tool calls"));
      for(const t of result.trace)details.append(node("div",(t.ok?"✓ ":"× ")+t.tool+" · "+t.ms+" ms"));
      bubble.append(details);
    }
    if("speechSynthesis" in window){
      bubble.append(button("Listen",()=>{
        speechSynthesis.cancel();
        speechSynthesis.speak(new SpeechSynthesisUtterance(result.reply));
      },""));
    }
    const data=result.data||{};
    if(result.confirm) bubble.append(button("Confirm order",()=>ask("yes"),"primary consent"));
    if(data.order_id) bubble.append(button("Track order",()=>track(data.order_id)));
    for(const d of (data.items||[]).slice(0,5)){
      if(!d.quantity&&d.name&&(d.id||d.dish_id)){
        bubble.append(button("Add "+d.name+" · ₹"+d.price,()=>ask("add "+(d.id||d.dish_id))));
      }
    }
  }catch(error){
    reply.textContent=error.message;
  }finally{
    busy=false;$("send").disabled=false;
    scroll();await refresh();
  }
}
bind($("composer"),()=>ask($("message").value.trim()),"submit");
$("message").onkeydown=e=>{
  if(e.key==="Enter"&&!e.shiftKey&&!e.isComposing){
    e.preventDefault();
    if(!busy)$("composer").requestSubmit();
  }
};
for(const phrase of ["Spicy under ₹300","A dessert under 150","Vegetarian dinner without dairy"]){
  $("suggest").append(button(phrase,()=>ask(phrase)));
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
  recognition.onerror=e=>notice("Voice input unavailable: "+e.error);
  recognition.onend=()=>{mic.textContent="Dictate";mic.disabled=false;};
}
