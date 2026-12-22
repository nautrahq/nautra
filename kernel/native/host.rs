// SPDX-License-Identifier: Apache-2.0

pub fn nk_load(_space: i64, _m: &[u8], _code: &[u8], _heads: &[u8], _spans: &[u8]) -> i64 {
    -1
}

pub fn nk_enter(_space: i64, _m: &[u8], _regs: &[u8], _cache: &[u8], _budget: i64) -> i64 {
    -1
}

pub fn nk_drop(_id: i64) -> i64 {
    -1
}

pub fn nk_ready(_id: i64) -> i64 {
    -1
}

pub fn nk_clear(_space: i64, _lo: i64, _hi: i64) -> i64 {
    -1
}

pub fn nk_net_open(_name: &[u8], _port: i64) -> i64 {
    -111
}

pub fn nk_net_refused(_what: i64, _text: &[u8], _port: i64) -> i64 {
    0
}

pub fn nk_net_send(_id: i64, _m: &[u8], _at: i64, _count: i64) -> i64 {
    -32
}

pub fn nk_net_recv(_id: i64, _m: &[u8], _at: i64, _count: i64, _wait: i64) -> i64 {
    0
}

pub fn nk_net_ready(_id: i64) -> i64 {
    16
}

pub fn nk_net_wait(_ms: i64) -> i64 {
    0
}

pub fn nk_net_close(_id: i64) -> i64 {
    0
}

pub fn nk_net_listen(_port: i64) -> i64 {
    0
}

pub fn nk_net_accept(_id: i64) -> i64 {
    -11
}

pub fn nk_net_peer(_id: i64) -> i64 {
    0
}

pub fn nk_net_shut(_id: i64) -> i64 {
    0
}

pub fn nk_net_trust(_buffer: &[u8]) -> i64 {
    0
}

pub fn nk_input(_buffer: &[u8], _at: i64, _count: i64) -> i64 {
    -95
}

pub fn nk_vacate(_m: &[u8], _from: i64, _to: i64) -> i64 {
    0
}

pub fn nk_placed(_frames: &[u8]) -> i64 {
    0
}

pub fn nk_direct_enter(_space: i64, _m: &[u8], _budget: i64) -> i64 {
    -1
}

pub fn nk_direct_forked(_parent: i64, _child: i64) -> i64 {
    0
}

pub fn nk_direct_gone(_ident: i64) -> i64 {
    0
}

pub fn nk_signalled() -> i64 {
    0
}

pub fn nk_input_ready() -> i64 {
    1
}

pub fn nk_exit(code: i64) -> i64 {
    std::process::exit(code as i32)
}

pub fn nk_layer_open(_path: &[u8]) -> i64 {
    -1
}

pub fn nk_layer_size(_id: i64) -> i64 {
    -1
}

pub fn nk_layer_read(_id: i64, _out: &[u8], _to: i64, _from: i64, _count: i64) -> i64 {
    -1
}
