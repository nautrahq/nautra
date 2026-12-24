// SPDX-License-Identifier: Apache-2.0
//! class: B — the Linux kernel guest.

use std::sync::atomic::{AtomicI64, Ordering};
use std::sync::{Arc, OnceLock};

use tokio::signal::unix::{signal, SignalKind};
use tokio::sync::Notify;

static ASKED: AtomicI64 = AtomicI64::new(0);

pub(super) fn heard() -> Arc<Notify> {
    static WAKE: OnceLock<Arc<Notify>> = OnceLock::new();
    WAKE.get_or_init(|| {
        let wake = Arc::new(Notify::new());
        for kind in [SignalKind::terminate(), SignalKind::interrupt(), SignalKind::hangup(), SignalKind::quit(), SignalKind::user_defined1(), SignalKind::user_defined2()] {
            let Ok(mut heard) = signal(kind) else { continue };
            let wake = wake.clone();
            tokio::spawn(async move {
                while heard.recv().await.is_some() {
                    ASKED.fetch_or(1 << kind.as_raw_value(), Ordering::SeqCst);
                    wake.notify_one();
                }
            });
        }
        wake
    })
    .clone()
}

pub(super) fn waiting() -> bool {
    ASKED.load(Ordering::SeqCst) != 0
}

pub(super) fn taken() -> i64 {
    let all = ASKED.load(Ordering::SeqCst);
    if all == 0 {
        return 0;
    }
    let one = all.trailing_zeros();
    ASKED.fetch_and(!(1 << one), Ordering::SeqCst);
    i64::from(guest(one as i32))
}

fn guest(host: i32) -> i32 {
    match host {
        libc::SIGUSR1 => 10,
        libc::SIGUSR2 => 12,
        same => same,
    }
}
