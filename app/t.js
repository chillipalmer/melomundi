const g=i=>document.getElementById(i),L=x=>{g("log").textContent+=(performance.now()/1000).toFixed(1)+" "+x+"\n"};
Player.mount(g("box"),(w,i)=>L("player: "+w+" "+(i??"")));
addEventListener("message",e=>{try{const m=JSON.parse(e.data);if(m.event!=="infoDelivery"||m.info?.playerState!=null)L("msg "+m.event+" "+JSON.stringify(m.info?.playerState??m.info??"").slice(0,80))}catch{}});
g("a").onclick=()=>{L("press A");Player.play("v",["9tZPmSv6DTs","M7lc1UVf-VE","jNQXAC9IVRw"])};g("b").onclick=()=>{L("press B");Player.play("y","jNQXAC9IVRw")};
g("f").onclick=()=>Player.fade(2000,()=>L("faded"));g("c").onclick=()=>{L("press Deezer");Player.play("a","27")};g("d").onclick=()=>Player.widget("a","27");g("s").onclick=()=>Player.stop();
document.addEventListener("securitypolicyviolation",e=>L("CSP "+e.violatedDirective+" "+e.blockedURI));
