// SPDX-License-Identifier: Apache-2.0
// How many instructions of each ELF file's executable sections name each general register.
#define main rewrite_main
#include "rewrite.c"
#undef main
int main(int argc, char **argv) {
    for (int f = 1; f < argc; f++) {
        int fd = open(argv[f], O_RDONLY);
        struct stat st;
        if (fd < 0 || fstat(fd, &st)) { perror(argv[f]); continue; }
        uint8_t *file = mmap(0, (size_t)st.st_size, PROT_READ, MAP_PRIVATE, fd, 0);
        Elf64_Ehdr *eh = (Elf64_Ehdr *)file;
        Elf64_Shdr *sh = (Elf64_Shdr *)(file + eh->e_shoff);
        uint64_t all = 0, by[31] = {0};
        for (int s = 0; s < eh->e_shnum; s++) {
            if (!(sh[s].sh_flags & 4) || sh[s].sh_type != 1) continue;
            uint32_t *words = (uint32_t *)(file + sh[s].sh_offset);
            for (uint64_t i = 0; i < sh[s].sh_size / 4; i++) {
                struct Da64Inst d;
                memset(&d, 0, sizeof d);
                da64_decode(words[i], &d);
                all++;
                for (int r = 0; r < 31; r++) if (names(&d, r)) by[r]++;
            }
        }
        printf("%s: %llu instructions; share that names each register:\n ", argv[f], (unsigned long long)all);
        for (int r = 0; r < 31; r++) printf(" x%d %.2f%%", r, 100.0 * (double)by[r] / (double)all);
        printf("\n");
    }
    return 0;
}
