// Read-only AURORA shadow evaluation. Pass chronological decoded STATUS objects.
// Begins with the first flat snapshot on the excluded venue. Never reallocates cash.
// MDD is sampled over this window. Historical results are diagnostic only.
function shadow(rows, venue) {
  const base=rows.find(x=>!x.holdings.some(h=>h.venue===venue));
  if(!base) throw Error("No flat start");
  const summary=x=>x.venues[venue].trade_summary;
  let last, peak=[0,0], dd=[0,0], values, n=0;
  for(const x of rows.slice(rows.indexOf(base))){
    const t=Date.parse(x.asof), h=x.holdings;
    const sum=f=>h.reduce((v,p)=>v+f(p),0);
    const realized=Object.values(x.venues).reduce((v,s)=>v+s.trade_summary.net_realized_krw,0);
    if(!Number.isFinite(t)||!x.valid||x.stale_venues.length||x.mode!=="PAPER_ONLY"||
      x.version!==base.version||x.start!==base.start||x.end!==base.end||
      x.initial_krw!==5000000||x.fx_krw_usdt_fixed!==1345.5||!x.risk_brake.active||
      (last && (t<=last.t||t-last.t>90000||x.trades<last.trades))||
      h.some(p=>!(t-Date.parse(p.marked_at)>=0&&t-Date.parse(p.marked_at)<=90_000))||
      !(Math.abs(x.nav_krw-x.cash_krw-sum(p=>p.value_krw))<.06)||
      !(Math.abs(x.nav_krw-5000000-realized-sum(p=>p.value_krw-p.entry_krw))<.1)||
      !(Math.abs(x.net_return_pct-(x.nav_krw/50000-100))<.0001)||
      !(Math.abs(x.cash_weight_pct+sum(p=>p.weight_pct)-100)<.005)) throw Error("Invalid snapshot "+x.asof);
    const excluded=summary(x).net_realized_krw-summary(base).net_realized_krw+
      sum(p=>p.venue===venue?p.value_krw-p.entry_krw:0);
    values=[x.nav_krw,x.nav_krw-excluded];
    values.forEach((v,i)=>{peak[i]=Math.max(peak[i],v);dd[i]=Math.max(dd[i],100*(1-v/peak[i]))});
    last={t,trades:x.trades}; n++;
  }
  return {venue,n,start:base.asof,end:rows.at(-1).asof,closed:summary(rows.at(-1)).closed-summary(base).closed,
    pnlActualAndShadow:values.map(v=>v-base.nav_krw),mddActualAndShadow:dd};
}
if(typeof module!=="undefined") module.exports=shadow;
