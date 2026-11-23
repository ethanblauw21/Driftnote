//! rl-rebuild SRC.rl DST.rl
//!
//! Writes a new store holding exactly SRC's published checkpoint (its snapshot), with an empty WAL positioned
//! at the checkpoint's LSN. Everything committed after that checkpoint is dropped: use it when replaying the WAL
//! is what fails (2026-11-19: "WAL commit timestamp N must advance past N"). SRC is opened read-only and never
//! written; DST is created exclusively, so an existing file is refused. Check what the WAL tail held before
//! trusting the result (docs/upkeep.md).
use relate_executor::Graph;
use relate_storage::{
    checkpoint_with_lsn, init_empty_wal, load, parse_uri_creating, parse_uri_opening, published_checkpoint_lsn,
    SnapshotCodecKind,
};

fn main() {
    let mut args = std::env::args().skip(1);
    let (Some(src), Some(dst)) = (args.next(), args.next()) else {
        eprintln!("usage: rl-rebuild SRC.rl DST.rl");
        std::process::exit(2);
    };
    let source = parse_uri_opening(&src, None, None, true).expect("open SRC read-only");
    let lsn = published_checkpoint_lsn(&source).expect("read SRC's checkpoint LSN");
    let graph: Graph = load(&source).expect("load SRC's snapshot");
    drop(source);
    let dest = parse_uri_creating(&dst, None, Some(SnapshotCodecKind::Parquet)).expect("create DST");
    checkpoint_with_lsn(&dest, &graph, lsn, None).expect("write DST's checkpoint");
    init_empty_wal(&dest, lsn).expect("write DST's empty WAL");
    println!("rebuilt {dst} from {src}'s checkpoint at LSN {lsn}");
}
