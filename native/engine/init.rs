// SPDX-License-Identifier: Apache-2.0
//! class: D — OS plumbing. Judgment still here: the console lines it words (step 7).
//! nautra as the first process of a system (pid 1): a small virtual machine
//! whose kernel starts nautra directly, with no shell and no other program.
//!
//! The kernel treats pid 1 differently from every other process: a signal
//! whose default action is to end a process does nothing to it, a process
//! whose parent has ended becomes its child and stays a zombie until it is
//! waited for, and when it exits the kernel panics. So when nautra finds it
//! is pid 1 it splits in two before anything else happens. The parent stays
//! pid 1 and does only what a first process must: it waits for every child,
//! passes SIGTERM, SIGINT, SIGHUP, SIGQUIT, SIGUSR1 and SIGUSR2 on to nautra,
//! and when nautra ends it powers the machine off (or, in a container, exits
//! with nautra's exit code). The child goes on to run the command line as any
//! nautra would.
//!
//! When the kernel started it with nothing mounted (an initramfs), the parent
//! first mounts /proc, /sys and /dev, and makes /tmp. A file system that is
//! already there, as in a container, is left as it is. It then brings up the
//! loopback interface and, when the kernel command line has
//! `ip=ADDRESS::GATEWAY:NETMASK::DEVICE` (the kernel's own form, which many
//! distribution kernels are built without), gives that device the address
//! and the default route. Nothing else of networking is done: no DHCP, no
//! name servers.
//!
//! `NAUTRA_INIT=1` does the same when nautra is not pid 1: it then receives
//! the processes whose parents end, as pid 1 would. `NAUTRA_INIT_REPORT=N`
//! prints, every N seconds, the memory nautra holds and the memory the system
//! uses; it is for measuring and is off unless set.

/// Returns an empty string, or a message to print before going on. Returns
/// in the process that runs the command line; the process that stays pid 1
/// never returns.
#[cfg(target_os = "linux")]
pub fn nt_init(_request: &str) -> String {
    let forced = std::env::var("NAUTRA_INIT").is_ok_and(|value| value == "1");
    if std::process::id() != 1 && !forced {
        return String::new();
    }
    linux::first_process(forced)
}

#[cfg(not(target_os = "linux"))]
pub fn nt_init(_request: &str) -> String {
    String::new()
}

#[cfg(target_os = "linux")]
mod linux {
    /// Prints a line to stderr. Unlike `eprintln!` it does not panic when the
    /// line cannot be written (no console): a panic in pid 1 stops the kernel.
    macro_rules! say {
        ($($arg:tt)*) => {{
            use std::io::Write;
            let _ = writeln!(std::io::stderr(), $($arg)*);
        }};
    }

    use std::ffi::{c_char, c_int, c_long, c_ulong, c_void, CString};
    use std::path::Path;

    /// `sigset_t`: 128 bytes in glibc and in musl.
    #[repr(C)]
    struct SigSet([u64; 16]);

    #[repr(C)]
    struct TimeSpec {
        seconds: c_long,
        nanos: c_long,
    }

    unsafe extern "C" {
        fn mount(source: *const c_char, target: *const c_char, fstype: *const c_char, flags: c_ulong, data: *const c_void) -> c_int;
        fn fork() -> c_int;
        fn waitpid(pid: c_int, status: *mut c_int, options: c_int) -> c_int;
        fn kill(pid: c_int, signal: c_int) -> c_int;
        fn sigemptyset(set: *mut SigSet) -> c_int;
        fn sigaddset(set: *mut SigSet, signal: c_int) -> c_int;
        fn sigprocmask(how: c_int, set: *const SigSet, old: *mut SigSet) -> c_int;
        fn sigtimedwait(set: *const SigSet, info: *mut c_void, timeout: *const TimeSpec) -> c_int;
        fn sigwaitinfo(set: *const SigSet, info: *mut c_void) -> c_int;
        fn clock_gettime(clock: c_int, now: *mut TimeSpec) -> c_int;
        fn prctl(option: c_int, ...) -> c_int;
        fn reboot(command: c_int) -> c_int;
        fn sync();
    }

    const SIG_BLOCK: c_int = 0;
    const SIG_SETMASK: c_int = 2;
    const SIGCHLD: c_int = 17;
    /// The signals a first process passes on: those a person or a machine
    /// manager sends to stop or to nudge what runs.
    const PASSED_ON: [c_int; 6] = [1, 2, 3, 10, 12, 15];
    const WNOHANG: c_int = 1;
    const CLOCK_BOOTTIME: c_int = 7;
    const PR_SET_CHILD_SUBREAPER: c_int = 36;
    const RB_POWER_OFF: c_int = 0x4321_fedc_u32 as c_int;
    const MS_NOSUID: c_ulong = 2;
    const MS_NODEV: c_ulong = 4;
    const MS_NOEXEC: c_ulong = 8;

    pub fn first_process(forced: bool) -> String {
        // Nothing is mounted only when the kernel itself started nautra.
        let booted = std::process::id() == 1 && !Path::new("/proc/self").exists();
        if booted {
            mount_missing();
            network::bring_up();
            say!("nautra: pid 1, {:.1} ms after the kernel started", since_boot_ms());
        }
        if forced && std::process::id() != 1 {
            unsafe { prctl(PR_SET_CHILD_SUBREAPER, 1 as c_ulong, 0 as c_ulong, 0 as c_ulong, 0 as c_ulong) };
        }
        let mut waited = SigSet([0; 16]);
        let mut before = SigSet([0; 16]);
        unsafe {
            sigemptyset(&mut waited);
            sigaddset(&mut waited, SIGCHLD);
            for signal in PASSED_ON {
                sigaddset(&mut waited, signal);
            }
            // Blocked before the split, so that no signal arrives between the
            // two and is lost; the child takes its mask back at once.
            sigprocmask(SIG_BLOCK, &waited, &mut before);
        }
        let child = unsafe { fork() };
        if child < 0 {
            unsafe { sigprocmask(SIG_SETMASK, &before, std::ptr::null_mut()) };
            return "cannot start the workload process as pid 1; running without waiting for orphans".to_owned();
        }
        if child == 0 {
            unsafe { sigprocmask(SIG_SETMASK, &before, std::ptr::null_mut()) };
            return String::new();
        }
        let code = wait_for(child, &waited);
        if booted {
            say!("nautra: exited with code {code}; powering off");
            unsafe {
                sync();
                reboot(RB_POWER_OFF);
            }
        }
        std::process::exit(code)
    }

    /// Waits for every child, passes signals on to `child`, and returns its
    /// exit code once it has ended.
    fn wait_for(child: c_int, waited: &SigSet) -> i32 {
        let report = std::env::var("NAUTRA_INIT_REPORT").ok().and_then(|seconds| seconds.parse::<c_long>().ok()).filter(|seconds| *seconds > 0);
        loop {
            let signal = match report {
                Some(seconds) => {
                    let timeout = TimeSpec { seconds, nanos: 0 };
                    let signal = unsafe { sigtimedwait(waited, std::ptr::null_mut(), &timeout) };
                    if signal < 0 {
                        print_report(child);
                        continue;
                    }
                    signal
                }
                None => unsafe { sigwaitinfo(waited, std::ptr::null_mut()) },
            };
            if signal < 0 {
                continue;
            }
            if signal != SIGCHLD {
                unsafe { kill(child, signal) };
                continue;
            }
            loop {
                let mut status: c_int = 0;
                let pid = unsafe { waitpid(-1, &mut status, WNOHANG) };
                if pid <= 0 {
                    break;
                }
                if pid == child {
                    return exit_code(status);
                }
            }
        }
    }

    /// As a shell reports it: the code, or 128 and the signal that ended it.
    fn exit_code(status: c_int) -> i32 {
        let signal = status & 0x7f;
        if signal == 0 { (status >> 8) & 0xff } else { 128 + signal }
    }

    fn mount_missing() {
        let mounts: [(&str, &str, &str, c_ulong, &str); 3] = [
            ("/proc", "proc", "/proc/self", MS_NOSUID | MS_NODEV | MS_NOEXEC, ""),
            ("/sys", "sysfs", "/sys/kernel", MS_NOSUID | MS_NODEV | MS_NOEXEC, ""),
            ("/dev", "devtmpfs", "/dev/null", MS_NOSUID, "mode=0755"),
        ];
        for (target, fstype, present, flags, data) in mounts {
            if Path::new(present).exists() {
                continue;
            }
            let _ = std::fs::create_dir_all(target);
            let (target_c, fstype_c, data_c) = (cstr(target), cstr(fstype), cstr(data));
            let failed = unsafe { mount(fstype_c.as_ptr(), target_c.as_ptr(), fstype_c.as_ptr(), flags, data_c.as_ptr().cast()) } != 0;
            if failed {
                say!("nautra: cannot mount {fstype} on {target}: {}", std::io::Error::last_os_error());
            }
        }
        if !Path::new("/tmp").exists() && std::fs::create_dir_all("/tmp").is_ok() {
            use std::os::unix::fs::PermissionsExt;
            let _ = std::fs::set_permissions("/tmp", std::fs::Permissions::from_mode(0o1777));
        }
    }

    /// The loopback device, and the one device `ip=` on the kernel command
    /// line names, configured with ioctls on a socket.
    pub(super) mod network {
        use std::ffi::{c_int, c_ulong, c_void};
        use std::net::Ipv4Addr;

        unsafe extern "C" {
            fn socket(domain: c_int, kind: c_int, protocol: c_int) -> c_int;
            fn ioctl(fd: c_int, request: c_ulong, ...) -> c_int;
            fn close(fd: c_int) -> c_int;
        }

        const AF_INET: c_int = 2;
        const SOCK_DGRAM: c_int = 2;
        const SIOCGIFFLAGS: c_ulong = 0x8913;
        const SIOCSIFFLAGS: c_ulong = 0x8914;
        const SIOCSIFADDR: c_ulong = 0x8916;
        const SIOCSIFNETMASK: c_ulong = 0x891c;
        const SIOCADDRT: c_ulong = 0x890b;
        const IFF_UP: i16 = 1;
        const RTF_UP: u16 = 1;
        const RTF_GATEWAY: u16 = 2;

        /// `struct sockaddr_in`, 16 bytes.
        #[repr(C)]
        #[derive(Clone, Copy, Default)]
        struct SockAddr {
            family: u16,
            port: u16,
            address: [u8; 4],
            zero: [u8; 8],
        }

        fn inet(address: Ipv4Addr) -> SockAddr {
            SockAddr { family: AF_INET as u16, address: address.octets(), ..SockAddr::default() }
        }

        /// `struct ifreq`: a name, then a union of 24 bytes.
        #[repr(C)]
        struct IfReq {
            name: [u8; 16],
            data: [u8; 24],
        }

        /// `struct rtentry`.
        #[repr(C)]
        struct RtEntry {
            pad1: c_ulong,
            destination: SockAddr,
            gateway: SockAddr,
            mask: SockAddr,
            flags: u16,
            pad2: i16,
            pad3: c_ulong,
            pad4: *mut c_void,
            metric: i16,
            device: *mut i8,
            window: c_ulong,
            irtt: u16,
        }

        /// What `ip=` says, when it names an address and a device.
        #[derive(Debug, PartialEq)]
        pub struct Static {
            pub address: Ipv4Addr,
            pub gateway: Option<Ipv4Addr>,
            pub netmask: Ipv4Addr,
            pub device: String,
        }

        /// `ip=<client>:<server>:<gateway>:<netmask>:<hostname>:<device>:...`
        pub fn parse(cmdline: &str) -> Option<Static> {
            let value = cmdline.split_whitespace().find_map(|word| word.strip_prefix("ip="))?;
            let fields: Vec<&str> = value.split(':').collect();
            let address = fields.first()?.parse().ok()?;
            let gateway = fields.get(2).and_then(|text| text.parse().ok());
            let netmask = fields.get(3).and_then(|text| text.parse().ok()).unwrap_or(Ipv4Addr::new(255, 255, 255, 0));
            let device = fields.get(5).filter(|name| !name.is_empty() && name.len() < 16)?.to_string();
            Some(Static { address, gateway, netmask, device })
        }

        fn request(name: &str) -> IfReq {
            let mut req = IfReq { name: [0; 16], data: [0; 24] };
            req.name[..name.len().min(15)].copy_from_slice(&name.as_bytes()[..name.len().min(15)]);
            req
        }

        fn set_address(fd: c_int, name: &str, which: c_ulong, address: Ipv4Addr) -> bool {
            let mut req = request(name);
            let addr = inet(address);
            unsafe { std::ptr::copy_nonoverlapping((&addr as *const SockAddr).cast::<u8>(), req.data.as_mut_ptr(), 16) };
            unsafe { ioctl(fd, which, &mut req) == 0 }
        }

        fn up(fd: c_int, name: &str) -> bool {
            let mut req = request(name);
            if unsafe { ioctl(fd, SIOCGIFFLAGS, &mut req) } != 0 {
                return false;
            }
            let flags = i16::from_ne_bytes([req.data[0], req.data[1]]) | IFF_UP;
            req.data[..2].copy_from_slice(&flags.to_ne_bytes());
            unsafe { ioctl(fd, SIOCSIFFLAGS, &mut req) == 0 }
        }

        pub fn bring_up() {
            let fd = unsafe { socket(AF_INET, SOCK_DGRAM, 0) };
            if fd < 0 {
                return;
            }
            if !up(fd, "lo") {
                say!("nautra: cannot bring up lo: {}", std::io::Error::last_os_error());
            }
            let cmdline = std::fs::read_to_string("/proc/cmdline").unwrap_or_default();
            if let Some(config) = parse(&cmdline) {
                let done = set_address(fd, &config.device, SIOCSIFADDR, config.address)
                    && set_address(fd, &config.device, SIOCSIFNETMASK, config.netmask)
                    && up(fd, &config.device);
                if !done {
                    say!("nautra: cannot configure {}: {}", config.device, std::io::Error::last_os_error());
                } else if let Some(gateway) = config.gateway {
                    let mut device = std::ffi::CString::new(config.device.clone()).unwrap_or_default().into_bytes_with_nul();
                    let mut route = RtEntry {
                        pad1: 0,
                        destination: inet(Ipv4Addr::UNSPECIFIED),
                        gateway: inet(gateway),
                        mask: inet(Ipv4Addr::UNSPECIFIED),
                        flags: RTF_UP | RTF_GATEWAY,
                        pad2: 0,
                        pad3: 0,
                        pad4: std::ptr::null_mut(),
                        metric: 0,
                        device: device.as_mut_ptr().cast(),
                        window: 0,
                        irtt: 0,
                    };
                    // The kernel may have set it already, from the same `ip=`.
                    let _ = unsafe { ioctl(fd, SIOCADDRT, &mut route) };
                }
            }
            unsafe { close(fd) };
        }
    }

    fn cstr(text: &str) -> CString {
        CString::new(text).unwrap_or_default()
    }

    fn since_boot_ms() -> f64 {
        let mut now = TimeSpec { seconds: 0, nanos: 0 };
        unsafe { clock_gettime(CLOCK_BOOTTIME, &mut now) };
        now.seconds as f64 * 1000.0 + now.nanos as f64 / 1_000_000.0
    }

    fn print_report(child: c_int) {
        let field = |text: &str, name: &str| -> Option<u64> {
            text.lines().find(|line| line.starts_with(name)).and_then(|line| line.split_whitespace().nth(1)).and_then(|value| value.parse().ok())
        };
        let status = std::fs::read_to_string(format!("/proc/{child}/status")).unwrap_or_default();
        let meminfo = std::fs::read_to_string("/proc/meminfo").unwrap_or_default();
        let rss = field(&status, "VmRSS:").unwrap_or(0);
        let total = field(&meminfo, "MemTotal:").unwrap_or(0);
        let available = field(&meminfo, "MemAvailable:").unwrap_or(0);
        say!("nautra: report rss_kib={rss} system_used_kib={} pid1_rss_kib={}", total.saturating_sub(available), field(&std::fs::read_to_string("/proc/self/status").unwrap_or_default(), "VmRSS:").unwrap_or(0));
    }
}
