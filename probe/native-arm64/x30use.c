// SPDX-License-Identifier: Apache-2.0
// How a guest's code writes x30: a link, a load back from its frame, or anything else,
// in which case x30 may be carrying data and not a return address.
#include <fcntl.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include "disarm64.h"

typedef struct { unsigned char e_ident[16]; uint16_t e_type, e_machine; uint32_t e_version; uint64_t e_entry, e_phoff, e_shoff; uint32_t e_flags; uint16_t e_ehsize, e_phentsize, e_phnum, e_shentsize, e_shnum, e_shstrndx; } Elf64_Ehdr;
typedef struct { uint32_t sh_name, sh_type; uint64_t sh_flags, sh_addr, sh_offset, sh_size; uint32_t sh_link, sh_info; uint64_t sh_addralign, sh_entsize; } Elf64_Shdr;

int main(int argc, char **argv) {
    int fd = open(argv[1], O_RDONLY);
    struct stat st;
    fstat(fd, &st);
    uint8_t *file = mmap(0, st.st_size, PROT_READ, MAP_PRIVATE, fd, 0);
    Elf64_Ehdr *eh = (Elf64_Ehdr *)file;
    Elf64_Shdr *sh = (Elf64_Shdr *)(file + eh->e_shoff);
    uint64_t total = 0, link = 0, from_sp = 0, from_other = 0, other = 0, reads = 0, read_ret = 0, read_store_sp = 0, read_other = 0, shown = 0;
    for (int s = 0; s < eh->e_shnum; s++) {
        if (!(sh[s].sh_flags & 4) || sh[s].sh_type != 1) continue;
        uint32_t *words = (uint32_t *)(file + sh[s].sh_offset);
        for (uint64_t i = 0; i < sh[s].sh_size / 4; i++) {
            uint32_t w = words[i];
            struct Da64Inst d;
            da64_decode(w, &d);
            if (d.mnem == DA64I_UNKNOWN) continue;
            total++;
            if (d.mnem == DA64I_BL || d.mnem == DA64I_BLR) { link++; continue; }
            if (d.mnem == DA64I_RET) { read_ret++; continue; }
            int g = DA64_GROUP(d.mnem);
            bool branch = g == DA64G_BRANCH || g == DA64G_BCOND || g == DA64G_BRANCHREG || g == DA64G_CBZ || g == DA64G_TBZ;
            bool store = strncmp("st", (char[128]){0}, 0) == 0 && false;
            char text[128];
            da64_format(&d, text);
            store = strncmp(text, "st", 2) == 0;
            bool mem_sp = false, mem_any = false;
            for (int o = 0; o < 5; o++) {
                int t = d.ops[o].type;
                if (t >= DA_OP_MEMUOFF && t <= DA_OP_MEMINC) { mem_any = true; if (d.ops[o].reg == 31) mem_sp = true; }
            }
            // which GP operands name x30, and whether this instruction writes them
            bool names = false;
            for (int o = 0; o < 5; o++)
                if ((d.ops[o].type == DA_OP_REGGP || d.ops[o].type == DA_OP_REGGPEXT) && d.ops[o].reg == 30) names = true;
            if (!names) continue;
            bool pair_load = strncmp(text, "ldp", 3) == 0;
            bool writes = !store && !branch && ((d.ops[0].type == DA_OP_REGGP && d.ops[0].reg == 30) || (pair_load && d.ops[1].type == DA_OP_REGGP && d.ops[1].reg == 30));
            if (strncmp(text, "cmp", 3) == 0 || strncmp(text, "tst", 3) == 0 || strncmp(text, "cmn", 3) == 0) writes = false;
            if (writes) {
                if (mem_sp) from_sp++;
                else if (mem_any) from_other++;
                else { other++; if (shown++ < 12) printf("    %s\n", text); }
            } else {
                reads++;
                if (store && mem_sp) read_store_sp++;
                else read_other++;
            }
        }
    }
    printf("%s: %llu instructions\n  links (bl, blr): %llu; ret: %llu\n  writes of x30: loaded from the stack %llu, loaded from elsewhere %llu, anything else %llu\n  reads of x30: stored to the stack %llu, anything else %llu\n",
           argv[1], (unsigned long long)total, (unsigned long long)link, (unsigned long long)read_ret, (unsigned long long)from_sp, (unsigned long long)from_other, (unsigned long long)other, (unsigned long long)read_store_sp, (unsigned long long)read_other);
    return 0;
}
