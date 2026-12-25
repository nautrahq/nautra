//! Which branches of a translated unit are rarely taken, said to the compiler
//! (the `metadata.code.branch_hint` section) so that it puts what they lead to
//! after the rest of the unit: a page looked up, a way out to the interpreter,
//! and the end of the time a run was given.

use wasmparser::{BinaryReader, FunctionBody, Operator};

/// The function that looks a page up, a local of a unit
/// (kernel/packages/arm64/src/translate.almd: l_done), and where in the state it says how it
/// left (at_left).
const LOOKUP: u32 = 2;
const AT_LEFT: u64 = 408;
const L_DONE: u32 = 4;

struct Open {
    at: Option<u32>,
    other: bool,
    leaves: bool,
}

pub(super) fn of(body: &[u8]) -> Option<Vec<(u32, bool)>> {
    let mut ops = FunctionBody::new(BinaryReader::new(body, 0)).get_operators_reader().ok()?;
    let mut open: Vec<Open> = Vec::new();
    let mut found = Vec::new();
    let (mut looks, mut before, mut marked) = (0, false, false);
    while !ops.eof() {
        let at = u32::try_from(ops.original_position()).ok()?;
        let op = ops.read().ok()?;
        looks = match (&op, looks) {
            (Operator::LocalGet { local_index }, _) if *local_index == L_DONE => 1,
            (Operator::I64Const { .. }, 1) => 2,
            (Operator::I64GeS, 2) => 3,
            _ => 0,
        };
        let marks = matches!(op, Operator::I64Store { memarg } if memarg.offset == AT_LEFT);
        match op {
            Operator::BrIf { .. } if marked => found.push((at, false)),
            Operator::If { .. } => open.push(Open { at: Some(at), other: false, leaves: before }),
            Operator::Block { .. } | Operator::Loop { .. } => open.push(Open { at: None, other: false, leaves: false }),
            Operator::Else => open.last_mut()?.other = true,
            Operator::Call { function_index: LOOKUP } => {
                if let Some(last) = open.last_mut() {
                    last.leaves = true;
                }
            }
            Operator::Return => {
                if let Some(last) = open.last_mut() {
                    last.leaves = true;
                }
            }
            Operator::I64Store { memarg } if memarg.offset == AT_LEFT => {
                if let Some(last) = open.last_mut() {
                    last.leaves = true;
                }
            }
            Operator::End => {
                if let Some(Open { at: Some(at), other: false, leaves: true }) = open.pop() {
                    found.push((at, false));
                }
            }
            _ => {}
        }
        before = looks == 3;
        marked = marks;
    }
    found.sort_unstable();
    found.dedup_by_key(|(at, _)| *at);
    Some(found)
}
