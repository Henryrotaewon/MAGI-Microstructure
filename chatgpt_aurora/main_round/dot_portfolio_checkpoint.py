"""Isolated portfolio checkpoint pack + readback verifier.
No production paths, no remote network, no real order/auth API. A future
approved single-writer relay may publish these exact bytes using checked
Git lease; local tests exercise files, hash, immutable prefix, restart."""
from pathlib import Path
from hashlib import sha256
import shutil,json
from preflight import require
from readiness_v2 import canonical
from dot_portfolio_migration import PortfolioMigration,META
CAPTURE_DIRS=("raw","strategy_candles","strategy_intents","exit_intents","funding_ranges","tier_evidence","portfolio_spot_intents","portfolio_spot_candles","portfolio_spot_exits","pilot_candles")
def file_hash(p):return sha256(Path(p).read_bytes()).hexdigest()
def eligible(rel,number):
    return rel.name==META or rel.name==f"aurora-candidate-r{number}.jsonl" or (rel.parts[0] in CAPTURE_DIRS and rel.suffix in (".json",".part",".image"))
def pack(runner,target,expected,*,runtime=False):
    require(isinstance(runner,PortfolioMigration),"isolated portfolio runner required")
    target=Path(target);require(target.name.startswith("portfolio-checkpoint-shadow-") and not target.exists(),"fresh isolated checkpoint")
    # Freeze the exact journal bytes under lease. Content-addressed raw and
    # immutable intent files can be copied outside it; never block the clock
    # worker on the growing evidence directory or a whole history replay.
    with runner.lease():
        verify=runner._runtime_replay if runtime else runner._replay
        _,_,_,_,_,rows=verify(expected)
        require(rows[-1]["hash"]==expected,"expected journal head mismatch")
        journal=runner.j.path.read_bytes()
        metadata=(runner.root/META).read_bytes()
    target.mkdir();dest=target/"checkpoint";dest.mkdir()
    files={}
    frozen={META:metadata,runner.j.path.name:journal}
    for name,data in frozen.items():
        q=dest/name;q.write_bytes(data);files[name]=file_hash(q)
    for p in sorted(runner.root.rglob("*")):
        if not p.is_file():continue
        rel=p.relative_to(runner.root)
        if str(rel) in frozen or not eligible(rel,runner.window.number) or any(x.startswith(".parts-") for x in rel.parts):continue
        require(not p.is_symlink(),"checkpoint symlink")
        q=dest/rel;q.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(p,q);files[str(rel)]=file_hash(q)
    m=dict(schema=1,paper_only=True,score_eligible=False,journal_head=expected,source_prefix=runner.meta["anchor"],files=files)
    if runner.ENGINE!="binance":m["engine"]=runner.ENGINE
    (target/"manifest.json").write_text(canonical(m))
    # For periodic publishing, prove the frozen checkpoint independently
    # without holding the active writer's lease. This also checks raw files
    # modified after their original validation before evidence is published.
    if runtime:
        from tempfile import TemporaryDirectory
        from dot_portfolio_spot_bridge import PortfolioSpotStrategy
        with TemporaryDirectory() as d:
            checked,_=restore(target,Path(d)/runner.root.name,runner.window,expected,fixture_mode=runner.fixture_mode)
            PortfolioSpotStrategy(checked).verify_intents(expected)
    return m
def restore(src,dst,window,expected,*,fixture_mode=False):
    src,dst=map(Path,(src,dst))
    require(src.name.startswith("portfolio-checkpoint-shadow-") and dst.name==f"aurora-portfolio-shadow-r{window.number}" and not dst.exists(),"isolated fresh restore required")
    m=json.loads((src/"manifest.json").read_text())
    require(m["schema"]==1 and m["paper_only"] is True and m["score_eligible"] is False and m["journal_head"]==expected,"checkpoint approval/anchor mismatch")
    root=src/"checkpoint";files={}
    for p in sorted(root.rglob("*")):
        if not p.is_file():continue
        rel=p.relative_to(root)
        require(eligible(rel,window.number) and not p.is_symlink(),"unexpected file")
        files[str(rel)]=file_hash(p)
    require(files==m["files"],"checkpoint hash mismatch")
    engine=m.get("engine","binance")
    if engine=="okx_exception":
        from dot_okx_exception_portfolio import OKXPortfolio
        factory=OKXPortfolio
    else:
        require(engine=="binance","unsupported isolated engine")
        factory=PortfolioMigration
    shutil.copytree(root,dst);r=factory(dst,window,fixture_mode=fixture_mode)
    require(r.meta["anchor"]==m["source_prefix"],"source prefix anchor changed")
    result=r.replay(expected)
    return r,result
