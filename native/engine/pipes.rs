// SPDX-License-Identifier: Apache-2.0
//! class: D — OS plumbing. Removed at step 6b, with the copies of nautra it writes to.
//! Writing to a process that may have ended. A native Almide program leaves
//! SIGPIPE as the system has it, so that `nautra run … | head` ends as other
//! commands do; a write to a child that is gone would then end nautra too,
//! where it has to be a failure of that write and no more.

/// Has a pipe's own writes raise no signal, where the system can: on macOS
/// the signal is for the whole process, so no thread can hold it back.
#[cfg(target_vendor = "apple")]
pub(super) fn opened<P: std::os::fd::AsRawFd>(pipe: P) -> P {
    // SAFETY: the descriptor is open as long as `pipe` is, and this sets a
    // flag of its own that nothing else in nautra reads.
    unsafe { libc::fcntl(pipe.as_raw_fd(), libc::F_SETNOSIGPIPE, 1) };
    pipe
}

#[cfg(not(target_vendor = "apple"))]
pub(super) fn opened<P>(pipe: P) -> P {
    pipe
}

/// Runs a write to an `opened` pipe, with a closed one a failure it returns.
/// On Linux the signal is for the thread that wrote, which holds it back for
/// as long as it writes.
#[cfg(all(unix, not(target_vendor = "apple")))]
pub(super) fn may_fail<T>(write: impl FnOnce() -> T) -> T {
    // SAFETY: the sets are made by sigemptyset before they are read, and only
    // this thread's own mask is changed and its own signal taken.
    unsafe {
        let mut pipe = std::mem::zeroed::<libc::sigset_t>();
        let mut before = std::mem::zeroed::<libc::sigset_t>();
        libc::sigemptyset(&mut pipe);
        libc::sigemptyset(&mut before);
        libc::sigaddset(&mut pipe, libc::SIGPIPE);
        libc::pthread_sigmask(libc::SIG_BLOCK, &pipe, &mut before);
        let written = write();
        if libc::sigismember(&before, libc::SIGPIPE) == 0 {
            let mut waiting = std::mem::zeroed::<libc::sigset_t>();
            libc::sigemptyset(&mut waiting);
            libc::sigpending(&mut waiting);
            if libc::sigismember(&waiting, libc::SIGPIPE) == 1 {
                let mut taken = 0;
                libc::sigwait(&pipe, &mut taken);
            }
            libc::pthread_sigmask(libc::SIG_SETMASK, &before, std::ptr::null_mut());
        }
        written
    }
}

#[cfg(not(all(unix, not(target_vendor = "apple"))))]
pub(super) fn may_fail<T>(write: impl FnOnce() -> T) -> T {
    write()
}

#[cfg(all(test, unix))]
mod tests {
    use std::io::Write;
    use std::process::{Command, Stdio};

    #[test]
    fn a_child_that_does_not_read_fails_the_write_and_nothing_else() {
        // SAFETY: the default is what a native Almide program runs with.
        unsafe { libc::signal(libc::SIGPIPE, libc::SIG_DFL) };
        for _ in 0..2 {
            let mut child = Command::new("true").stdin(Stdio::piped()).spawn().unwrap();
            let mut pipe = super::opened(child.stdin.take().unwrap());
            assert!(child.wait().unwrap().success());
            let written = super::may_fail(|| pipe.write_all(&[7; 1 << 20]));
            assert_eq!(written.unwrap_err().kind(), std::io::ErrorKind::BrokenPipe);
        }
        let mut child = Command::new("cat").stdin(Stdio::piped()).stdout(Stdio::piped()).spawn().unwrap();
        let mut pipe = super::opened(child.stdin.take().unwrap());
        super::may_fail(|| pipe.write_all(b"read")).unwrap();
        drop(pipe);
        assert_eq!(child.wait_with_output().unwrap().stdout, b"read");
    }
}
