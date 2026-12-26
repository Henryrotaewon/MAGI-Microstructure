from datetime import datetime, timezone
import time
import strategy as S

def sample(price, now=None):
    end = int((now or time.time())//900)*900
    return [dict(candle_date_time_utc=datetime.fromtimestamp(end-i*900, timezone.utc).isoformat(),
                 trade_price=price*k, high_price=price*(k+0.002), candle_acc_trade_price=v)
            for i,k,v in [(0,0.8,1),(1,1,300),(2,0.99,100),(3,0.995,200)]]

if __name__ == "__main__":
    now=1800000000
    cs=sample(100,now)
    assert S.reclaim(cs,now)["close"] == 100
    assert not S.reclaim(cs[2:],now)
    assert not S.reclaim(cs,now+1800)
    cs[1]["candle_acc_trade_price"]=90
    assert not S.reclaim(cs,now)
    cs[1]["candle_acc_trade_price"]=300
    cs[2]["high_price"]=101
    assert not S.reclaim(cs,now)
    assert S.trail_width(100,105)==0.04 and S.trail_width(100,104)==0.10
    print("reclaim checks passed")
