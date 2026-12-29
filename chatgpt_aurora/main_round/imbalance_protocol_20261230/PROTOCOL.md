Pre-specified BTC spot depth pressure prospective experiment.
Five levels bid value/(bid+ask value) >=0.65 and spread <=0.05%, otherwise no selected long.
Separate after-signal updated actual book, 0.001 BTC analytical quantity, 10% displayed depth.
One independent observation each hour; sample exit actual 55-65m later. Missing samples stay missing.
Benchmark is same quote buy/exit regardless signal; selective uses cash if threshold is false.
Standard per-side 0.10% inclusive of host additional cost. Additional 0.10% per-side cost sensitivity.
No position order, no official score, no capital pooling, no tuning on these samples.
Before any promotion: >=24 valid paired observations and >=5 selected longs, positive net total
and positive stress total for selected longs, plus a second non-overlap prospective set.
Overlapping or missing samples are not rebased, and this is not an official executable strategy.
