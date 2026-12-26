// The translator of core.c with a guest that is functions of the C library of
// python:3.13-alpine that make no system call, called from outside, so the same work
// can be timed on the processor itself beside it.
#include "core.c"

// An ELF shared object placed with its address 0 at where, its own references made good.
struct image { uint8_t *where; uint8_t *file; uint32_t lo, hi; };
static struct image load(const char *path, uint8_t *where) {
    int fd = open(path, O_RDONLY);
    struct stat st;
    fstat(fd, &st);
    uint8_t *file = mmap(0, st.st_size, PROT_READ, MAP_PRIVATE, fd, 0);
    Elf64_Ehdr *eh = (Elf64_Ehdr *)file;
    Elf64_Phdr *ph = (Elf64_Phdr *)(file + eh->e_phoff);
    struct image im = {where, file, 0, 0};
    Elf64_Dyn *dyn = 0;
    for (int i = 0; i < eh->e_phnum; i++) {
        if (ph[i].p_type == 1) {
            memcpy(where + ph[i].p_vaddr, file + ph[i].p_offset, ph[i].p_filesz);
            if (ph[i].p_flags & 1) { im.lo = (uint32_t)ph[i].p_vaddr; im.hi = (uint32_t)(ph[i].p_vaddr + ph[i].p_filesz); }
        }
        if (ph[i].p_type == 2) dyn = (Elf64_Dyn *)(where + ph[i].p_vaddr);
    }
    uint64_t rela = 0, relasz = 0, relr = 0, relrsz = 0, symtab = 0, jmprel = 0, pltrelsz = 0;
    for (; dyn && dyn->d_tag; dyn++) {
        if (dyn->d_tag == 7) rela = dyn->d_val;
        if (dyn->d_tag == 8) relasz = dyn->d_val;
        if (dyn->d_tag == 36) relr = dyn->d_val;
        if (dyn->d_tag == 35) relrsz = dyn->d_val;
        if (dyn->d_tag == 6) symtab = dyn->d_val;
        if (dyn->d_tag == 23) jmprel = dyn->d_val;
        if (dyn->d_tag == 2) pltrelsz = dyn->d_val;
    }
    Elf64_Sym *syms = (Elf64_Sym *)(where + symtab);
    for (int pass = 0; pass < 2; pass++) {
        Elf64_Rela *r = (Elf64_Rela *)(where + (pass ? jmprel : rela));
        uint64_t count = (pass ? pltrelsz : relasz) / sizeof *r;
        if (!(pass ? jmprel : rela)) continue;
        for (uint64_t i = 0; i < count; i++) {
            uint32_t type = (uint32_t)r[i].r_info, sym = (uint32_t)(r[i].r_info >> 32);
            uint64_t *to = (uint64_t *)(where + r[i].r_offset);
            if (type == 1027) *to = (uint64_t)where + r[i].r_addend;
            else if (type == 1025 || type == 1026 || type == 257) *to = syms[sym].st_shndx ? (uint64_t)where + syms[sym].st_value + (type == 257 ? r[i].r_addend : 0) : 0;
        }
    }
    uint64_t *to = 0;
    for (uint64_t i = 0; i < relrsz / 8; i++) {
        uint64_t e = ((uint64_t *)(where + relr))[i];
        if (!(e & 1)) { to = (uint64_t *)(where + e); *to++ += (uint64_t)where; }
        else { for (int b = 1; b < 64; b++) if (e >> b & 1) to[b - 1] += (uint64_t)where; to += 63; }
    }
    return im;
}
static uint64_t symbol(struct image *im, const char *name) {
    Elf64_Ehdr *eh = (Elf64_Ehdr *)im->file;
    Elf64_Shdr *sh = (Elf64_Shdr *)(im->file + eh->e_shoff);
    for (int s = 0; s < eh->e_shnum; s++) {
        if (sh[s].sh_type != 11) continue;
        Elf64_Sym *syms = (Elf64_Sym *)(im->file + sh[s].sh_offset);
        const char *strs = (const char *)(im->file + sh[sh[s].sh_link].sh_offset);
        for (uint64_t i = 0; i < sh[s].sh_size / sizeof *syms; i++)
            if (syms[i].st_shndx && !strcmp(strs + syms[i].st_name, name)) return syms[i].st_value;
    }
    fprintf(stderr, "the guest's library has no %s\n", name);
    exit(2);
}

static struct ctx context;
static uint32_t way_out;
static uint64_t guest_call(uint32_t fn, uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3) {
    writable();
    uint32_t to = translate(fn, 0);
    executable();
    memset(context.g, 0, sizeof context.g);
    context.g[0] = a0; context.g[1] = a1; context.g[2] = a2; context.g[3] = a3;
    context.g[30] = base + way_out;
    context.sp = base + STACK_AT + STACK_SIZE - 64;
    context.resume = base + to;
    return jit_enter(&context);
}
static double now(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec + t.tv_nsec / 1e9;
}
static void *region(uint64_t at_, uint64_t size, int prot) {
    void *p = mmap((void *)(base + at_), size, prot, MAP_PRIVATE | MAP_ANON | MAP_FIXED, -1, 0);
    if (p == MAP_FAILED) { perror("mmap"); exit(2); }
    return p;
}

int main(int argc, char **argv) {
    const uint64_t G = 1ull << 32;
    char *all = mmap(NULL, 4 * G, PROT_NONE, MAP_PRIVATE | MAP_ANON, -1, 0);
    base = ((uint64_t)all + 2 * G - 1) & ~(G - 1);
    uint64_t *table = region(0, 0x10000, PROT_READ | PROT_WRITE);
    table[0] = (uint64_t)rt_direct; table[1] = (uint64_t)rt_indirect; table[2] = (uint64_t)rt_svc; table[3] = (uint64_t)rt_exit;
    mprotect(table, 0x10000, PROT_READ);
    uint64_t *block = region(BLOCK_AT, 0x20000, PROT_READ | PROT_WRITE);
    block[T_POINTER / 8] = base + BLOCK_AT + 0x10000;
    region(STACK_AT, STACK_SIZE, PROT_READ | PROT_WRITE);
    uint8_t *heap = region(HEAP_AT, HEAP_SIZE, PROT_READ | PROT_WRITE);
    uint8_t *guest = region(GUEST_AT, 0x200000, PROT_READ | PROT_WRITE);
    cache = region(CACHE_AT, CACHE_SIZE, PROT_READ | PROT_WRITE);
    is_writable = true;
    region(GUEST_AT ^ SHADOW, 0x200000, PROT_READ | PROT_WRITE);
    region(CACHE_AT ^ SHADOW, CACHE_SIZE, PROT_READ | PROT_WRITE);
    region(GUEST_AT ^ SHADOW_DATA, 0x200000, PROT_READ | PROT_WRITE);
    region(CACHE_AT ^ SHADOW_DATA, CACHE_SIZE, PROT_READ | PROT_WRITE);
    stubs = calloc(1 << 20, sizeof *stubs);
    stub_at = calloc(CACHE_SIZE / 4, sizeof *stub_at);

    struct image im = load(argv[1], guest);
    text_lo = GUEST_AT + im.lo;
    text_hi = GUEST_AT + im.hi;
    uint8_t *native = region(NATIVE_AT, 0x200000, PROT_READ | PROT_WRITE);
    struct image nat = load(argv[1], native);
    mprotect(native, (nat.hi + 0xffff) & ~0xffffu, PROT_READ | PROT_EXEC);
    __builtin___clear_cache((char *)native, (char *)native + nat.hi);

    used = 16;
    way_out = at(stub(3, (struct stub){.kind = TO_HOST}));
    context.thread = (uint64_t)block;
    context.base = base;

    uint32_t f_crypt = GUEST_AT + (uint32_t)symbol(&im, "crypt_r"), f_qsort = GUEST_AT + (uint32_t)symbol(&im, "qsort"), f_strcmp = GUEST_AT + (uint32_t)symbol(&im, "strcmp");
    uint64_t n_crypt = (uint64_t)native + symbol(&im, "crypt_r"), n_qsort = (uint64_t)native + symbol(&im, "qsort"), n_strcmp = (uint64_t)native + symbol(&im, "strcmp");

    // Work 1: a password hashed with SHA-512, 50,000 rounds.
    char *key = (char *)heap, *salt = (char *)heap + 256, *data_t = (char *)heap + 1024, *data_n = (char *)heap + 2048;
    strcpy(key, "correct horse battery staple");
    strcpy(salt, "$6$rounds=50000$nautrasalt");
    double t0 = now();
    char *got_t = (char *)guest_call(f_crypt, (uint64_t)key, (uint64_t)salt, (uint64_t)data_t, 0);
    double first = now() - t0, best_t = 1e9, best_n = 1e9;
    for (int i = 0; i < 5; i++) { t0 = now(); got_t = (char *)guest_call(f_crypt, (uint64_t)key, (uint64_t)salt, (uint64_t)data_t, 0); double d = now() - t0; if (d < best_t) best_t = d; }
    char *got_n = 0;
    for (int i = 0; i < 5; i++) { t0 = now(); got_n = ((char *(*)(const char *, const char *, void *))n_crypt)(key, salt, data_n); double d = now() - t0; if (d < best_n) best_n = d; }
    // The answer as Python's hashlib gives it by the published method, worked out apart from this program.
    const char *right = "$6$rounds=50000$nautrasalt$N51Y0hBdi0EnftX4yNOEUTxI8sT9zEUC4Z1GujYlBePmKIhdjvlIwENm/7X/wtcpdGElzSSpOomQgD9EC0WCk.";
    printf("crypt_r, SHA-512, 50,000 rounds: on the processor %.1f ms; translated %.1f ms (%.2f times), the first time %.1f ms; the translated answer is %s; the processor's own is %s\n",
           best_n * 1e3, best_t * 1e3, best_t / best_n, first * 1e3, got_t && !strcmp(got_t, right) ? "right" : "WRONG",
           got_n && !strcmp(got_n, right) ? "right" : "wrong (on macOS the system takes x18, which this code uses)");
    printf("  translated:       %s\n  on the processor: %s\n", got_t ? got_t : "(none)", got_n ? got_n : "(none)");

    // Work 2: 200,000 strings of 7 letters sorted, each comparison a call through a pointer.
    enum { COUNT = 200000 };
    char *fresh = malloc(COUNT * 8), *arr_t = (char *)heap + 0x100000, *arr_n = (char *)heap + 0x400000;
    uint64_t seed = 88172645463325252ull;
    for (int i = 0; i < COUNT * 8; i++) { seed ^= seed << 13; seed ^= seed >> 7; seed ^= seed << 17; fresh[i] = (i & 7) == 7 ? 0 : 'a' + seed % 26; }
    best_t = best_n = 1e9;
    memcpy(arr_t, fresh, COUNT * 8);
    t0 = now();
    guest_call(f_qsort, (uint64_t)arr_t, COUNT, 8, base + f_strcmp);
    first = now() - t0;
    for (int i = 0; i < 5; i++) { memcpy(arr_t, fresh, COUNT * 8); t0 = now(); guest_call(f_qsort, (uint64_t)arr_t, COUNT, 8, base + f_strcmp); double d = now() - t0; if (d < best_t) best_t = d; }
    for (int i = 0; i < 5; i++) { memcpy(arr_n, fresh, COUNT * 8); t0 = now(); ((void (*)(void *, uint64_t, uint64_t, uint64_t))n_qsort)(arr_n, COUNT, 8, n_strcmp); double d = now() - t0; if (d < best_n) best_n = d; }
    bool sorted = true;
    for (int i = 1; i < COUNT; i++) if (strcmp(arr_t + (i - 1) * 8, arr_t + i * 8) > 0) sorted = false;
    printf("qsort of 200,000 strings with strcmp: on the processor %.1f ms; translated %.1f ms (%.2f times), the first time %.1f ms; %s, %s\n",
           best_n * 1e3, best_t * 1e3, best_t / best_n, first * 1e3, sorted ? "sorted" : "NOT SORTED", !memcmp(arr_t, arr_n, COUNT * 8) ? "the same as on the processor" : "DIFFERS");
    printf("translated %llu guest instructions into %llu (%.0f%% longer); asked the runtime %llu times for a branch's target and %llu times for a jump through a register; entered the form that keeps x30 in memory at %llu places\n",
           (unsigned long long)translated_in, (unsigned long long)translated_out, 100.0 * (translated_out - translated_in) / translated_in, (unsigned long long)misses_direct, (unsigned long long)misses_indirect, (unsigned long long)data_entries);
    return 0;
}
