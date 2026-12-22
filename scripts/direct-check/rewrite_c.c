// SPDX-License-Identifier: Apache-2.0
// What the C that native/engine/direct_rewrite.rs was written from makes of one
// instruction: rewrite.c of the prototype (probe/native-arm64 of nautra's pull request
// 218), built the way the prototype's library builds it.
#include <fcntl.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
// On a Mac the prototype keeps x18 where on Linux it keeps the translator's own register:
// what is compared is what runs on Linux, wherever this is built.
#undef __APPLE__
#define main rewrite_main
#define VERIFY_BLOCKS_ONLY
#define TMP_REGISTER 13
#include "rewrite.c"
#undef main

// Its words, and 0 for the instruction itself, 1 for others in its place, 2 for a word
// the decoder does not know, 3 for one it cannot bring into the form.
int c_rewrite(uint32_t w, int link, uint32_t *words, int *count) {
    link_kept = link;
    int how = rewrite(w);
    *count = n;
    memcpy(words, out, (size_t)n * 4);
    return how;
}
