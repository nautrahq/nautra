// SPDX-License-Identifier: Apache-2.0
// Gives each instruction of an ELF file's executable sections to the LFI verifier by
// itself, and counts which are taken as they are and why the others are not.
#include <fcntl.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>
#include "lfiv.h"
#include "disarm64.h"

typedef struct { unsigned char e_ident[16]; uint16_t e_type, e_machine; uint32_t e_version; uint64_t e_entry, e_phoff, e_shoff; uint32_t e_flags; uint16_t e_ehsize, e_phentsize, e_phnum, e_shentsize, e_shnum, e_shstrndx; } Elf64_Ehdr;
typedef struct { uint32_t sh_name, sh_type; uint64_t sh_flags, sh_addr, sh_offset, sh_size; uint32_t sh_link, sh_info; uint64_t sh_addralign, sh_entsize; } Elf64_Shdr;
#define SHF_EXECINSTR 4
#define SHT_PROGBITS 1

static char last[200];
static void said(char *msg, size_t n) { if (!last[0]) snprintf(last, sizeof last, "%s", msg); }
static struct LFIVOptions opts = {.box = LFI_BOX_FULL, .err = said};
enum { AS_IS, MEM_ZERO, MEM_OFFSET, MEM_OTHER, SP, X30, RESERVED, INDIRECT, TLS, SVC, OTHER_SYS, UNKNOWN, ILLEGAL, KINDS };
static const char *names[KINDS] = {
    "taken as it is", "memory, base register and no offset (one instruction, other form)", "memory, base register and an offset (one more instruction)",
    "memory, other forms (register index, literal, pair with writeback)", "stack pointer changed", "x30 loaded or changed (a guard after it)",
    "writes x25, x27 or x28", "indirect branch or call through a register", "thread pointer read or written", "system call",
    "other system register or instruction", "not an instruction (data in the text)", "an instruction the verifier does not take"};

int main(int argc, char **argv) {
    int fd = open(argv[1], O_RDONLY);
    struct stat st;
    fstat(fd, &st);
    uint8_t *file = mmap(0, st.st_size, PROT_READ, MAP_PRIVATE, fd, 0);
    Elf64_Ehdr *eh = (Elf64_Ehdr *)file;
    Elf64_Shdr *sh = (Elf64_Shdr *)(file + eh->e_shoff);
    uint64_t count[KINDS] = {0}, total = 0, uses[32] = {0};
    for (int s = 0; s < eh->e_shnum; s++) {
        if (!(sh[s].sh_flags & SHF_EXECINSTR) || sh[s].sh_type != SHT_PROGBITS) continue;
        uint32_t *words = (uint32_t *)(file + sh[s].sh_offset);
        for (uint64_t i = 0; i < sh[s].sh_size / 4; i++) {
            uint32_t w = words[i];
            total++;
            struct Da64Inst d;
            da64_decode(w, &d);
            for (int o = 0; o < 5; o++)
                if ((d.ops[o].type == DA_OP_REGGP || d.ops[o].type == DA_OP_REGGPEXT || d.ops[o].type == DA_OP_REGGPINC) && d.ops[o].reg < 31) uses[d.ops[o].reg]++;
            last[0] = 0;
            if (lfiv_verify_arm64((char *)&w, 4, sh[s].sh_addr + i * 4, &opts)) { count[AS_IS]++; continue; }
            int kind = OTHER_SYS;
            if (strstr(last, "unknown instruction")) kind = UNKNOWN;
            else if (strstr(last, "svc")) kind = SVC;
            else if (strstr(last, "illegal instruction")) kind = ILLEGAL;
            else if (strstr(last, "sysreg")) kind = (w & 0xffffffe0) == 0xd53bd040 || (w & 0xffffffe0) == 0xd51bd040 ? TLS : OTHER_SYS;
            else if (strstr(last, "indirect branch")) kind = INDIRECT;
            else if (strstr(last, "x30 is unguarded")) kind = X30;
            else if (strstr(last, "illegal memory operand")) {
                kind = MEM_OTHER;
                for (int o = 0; o < 5; o++) {
                    if (d.ops[o].type == DA_OP_MEMUOFF) kind = d.ops[o].uimm16 == 0 ? MEM_ZERO : MEM_OFFSET;
                    if (d.ops[o].type == DA_OP_MEMSOFF) kind = d.ops[o].simm16 == 0 ? MEM_ZERO : MEM_OFFSET;
                }
            } else if (strstr(last, "modification of reserved register")) {
                kind = RESERVED;
                if ((d.ops[0].type == DA_OP_REGSP || d.ops[0].type == DA_OP_REGGP) && d.ops[0].reg == 31) kind = SP;
                if (d.ops[0].type == DA_OP_REGGP && d.ops[0].reg == 30) kind = X30;
            }
            count[kind]++;
        }
    }
    printf("%s: %llu instructions in executable sections\n", argv[1], (unsigned long long)total);
    for (int k = 0; k < KINDS; k++)
        if (count[k]) printf("  %6.2f%%  %9llu  %s\n", 100.0 * count[k] / total, (unsigned long long)count[k], names[k]);
    printf("  operands naming x18: %.2f%%, x25: %.2f%%, x27: %.2f%%, x28: %.2f%% of instructions\n", 100.0 * uses[18] / total, 100.0 * uses[25] / total, 100.0 * uses[27] / total, 100.0 * uses[28] / total);
    return 0;
}
