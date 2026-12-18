// pclient.c - minimal x86_64 client for the paradise_x86 kernel module.
// usage: pclient alive <pid>
//        pclient read <pid> <addr-hex> <size>   (raw bytes to stdout)
//        pclient selftest
#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <stdint.h>
#include <string.h>
#include <unistd.h>
#include <errno.h>
#include <sys/syscall.h>
#include <sys/ioctl.h>

#define IOCTL_ALIVE 0xc008570du
#define IOCTL_READ  0xc0285709u

struct memreq { int pid; uint32_t pad; uint64_t a, b, size, extra; };
struct alive_req { int pid; int alive; };

static int get_fd(void)
{
    int fd = -1;
    syscall(169L /* __NR_reboot x86_64 */, 0x7a3b9c4dUL, 0x2f8e1d6bUL, 0UL, &fd);
    return fd;
}

static char pattern[4096];
static char target[4096];

int main(int argc, char **argv)
{
    if (argc < 2) { fprintf(stderr, "usage: %s alive PID | read PID ADDR SIZE | selftest\n", argv[0]); return 1; }
    int fd = get_fd();
    if (fd < 0) { fprintf(stderr, "get_fd failed: fd=%d errno=%d\n", fd, errno); return 3; }
    if (!strcmp(argv[1], "alive")) {
        struct alive_req q;
        q.pid = atoi(argv[2]); q.alive = -1;
        int r = ioctl(fd, IOCTL_ALIVE, &q);
        fprintf(stderr, "alive ioctl rc=%d errno=%d\n", r, errno);
        printf("alive=%d\n", q.alive);
        return 0;
    }
    if (!strcmp(argv[1], "selftest")) {
        memset(pattern, 0x5a, sizeof(pattern));
        memset(target, 0, sizeof(target));
        struct memreq q = { (int)getpid(), 0, (uint64_t)(uintptr_t)pattern, (uint64_t)(uintptr_t)target, sizeof(pattern), 0 };
        int r = ioctl(fd, IOCTL_READ, &q);
        int ok = (r == 0) && (memcmp(pattern, target, sizeof(pattern)) == 0);
        printf("selftest rc=%d ok=%d\n", r, ok);
        return ok ? 0 : 4;
    }
    if (!strcmp(argv[1], "read")) {
        if (argc < 5) { fprintf(stderr, "read needs pid addr size\n"); return 1; }
        int pid = atoi(argv[2]);
        uint64_t addr = strtoull(argv[3], 0, 16);
        size_t size = (size_t)strtoull(argv[4], 0, 0);
        if (size == 0 || size > (64u << 20)) { fprintf(stderr, "bad size\n"); return 1; }
        void *buf = malloc(size);
        if (!buf) { fprintf(stderr, "malloc failed\n"); return 1; }
        struct memreq q = { pid, 0, addr, (uint64_t)(uintptr_t)buf, (uint64_t)size, 0 };
        int r = ioctl(fd, IOCTL_READ, &q);
        if (r != 0) { fprintf(stderr, "read ioctl rc=%d errno=%d\n", r, errno); return 2; }
        fwrite(buf, 1, size, stdout);
        return 0;
    }
    if (!strcmp(argv[1], "scan")) {
        // 设备端扫描：遍历 /proc/pid/maps 的 rw scudo:primary 段，8 字节对齐查找 value，
        // 只把命中地址打印回主机。用法: pclient scan <pid> <pattern-hex> [chunk-mb]
        if (argc < 4) { fprintf(stderr, "scan needs pid pattern\n"); return 1; }
        int pid = atoi(argv[2]);
        uint64_t pat = strtoull(argv[3], 0, 16);
        size_t chunk = 16u << 20;
        if (argc >= 5) {
            unsigned long mb = strtoul(argv[4], 0, 10);
            if (mb >= 1 && mb <= 64) chunk = (size_t)mb << 20;
        }
        char path[64];
        snprintf(path, sizeof(path), "/proc/%d/maps", pid);
        FILE *mf = fopen(path, "r");
        if (!mf) { fprintf(stderr, "open %s failed: %s\n", path, strerror(errno)); return 2; }
        unsigned char *buf = malloc(chunk);
        if (!buf) { fprintf(stderr, "malloc failed\n"); fclose(mf); return 1; }
        int nreg = 0, hitc = 0, fails = 0;
        unsigned long long total = 0;
        char line[1024];
        printf("#scan-v1\n");
        fflush(stdout);
        while (fgets(line, sizeof(line), mf)) {
            unsigned long long s = 0, e = 0;
            char perms[16] = {0};
            if (sscanf(line, "%llx-%llx %15s", &s, &e, perms) != 3) continue;
            if (strncmp(perms, "rw", 2) != 0) continue;
            if (!strstr(line, "scudo:primary")) continue;
            if (e <= s) continue;
            nreg++;
            for (unsigned long long a = s; a < e; ) {
                size_t n = (size_t)((e - a < (unsigned long long)chunk) ? (e - a) : (unsigned long long)chunk);
                struct memreq q = { pid, 0, (uint64_t)a, (uint64_t)(uintptr_t)buf, (uint64_t)n, 0 };
                int r = ioctl(fd, IOCTL_READ, &q);
                if (r == 0) {
                    total += n;
                    for (size_t i = 0; i + 8 <= n; i += 8) {
                        uint64_t v;
                        memcpy(&v, buf + i, 8);
                        if (v == pat) { printf("%llx\n", (unsigned long long)(a + i)); hitc++; }
                    }
                } else {
                    fails++;
                }
                a += n;
            }
        }
        fclose(mf);
        free(buf);
        fprintf(stderr, "scan regions=%d bytes=%llu hits=%d fails=%d\n", nreg, total, hitc, fails);
        return 0;
    }
    if (!strcmp(argv[1], "scan4")) {
        // 设备端 4 字节扫描: pclient scan4 <pid> <val(0xhex|dec)> [chunk-mb]，按 4 字节对齐找 uint32
        if (argc < 4) { fprintf(stderr, "scan4 needs pid value\n"); return 1; }
        int pid = atoi(argv[2]);
        uint32_t pat = (uint32_t)strtoull(argv[3], 0, 0);
        size_t chunk = 16u << 20;
        if (argc >= 5) {
            unsigned long mb = strtoul(argv[4], 0, 10);
            if (mb >= 1 && mb <= 64) chunk = (size_t)mb << 20;
        }
        char path[64];
        snprintf(path, sizeof(path), "/proc/%d/maps", pid);
        FILE *mf = fopen(path, "r");
        if (!mf) { fprintf(stderr, "open %s failed: %s\n", path, strerror(errno)); return 2; }
        unsigned char *buf = malloc(chunk);
        if (!buf) { fprintf(stderr, "malloc failed\n"); fclose(mf); return 1; }
        int nreg = 0, hitc = 0, fails = 0;
        unsigned long long total = 0;
        char line[1024];
        printf("#scan4-v1\n");
        fflush(stdout);
        while (fgets(line, sizeof(line), mf)) {
            unsigned long long s = 0, e = 0;
            char perms[16] = {0};
            if (sscanf(line, "%llx-%llx %15s", &s, &e, perms) != 3) continue;
            if (strncmp(perms, "rw", 2) != 0) continue;
            if (!strstr(line, "scudo:primary")) continue;
            if (e <= s) continue;
            nreg++;
            for (unsigned long long a = s; a < e; ) {
                size_t n = (size_t)((e - a < (unsigned long long)chunk) ? (e - a) : (unsigned long long)chunk);
                struct memreq q = { pid, 0, (uint64_t)a, (uint64_t)(uintptr_t)buf, (uint64_t)n, 0 };
                int r = ioctl(fd, IOCTL_READ, &q);
                if (r == 0) {
                    total += n;
                    for (size_t i = 0; i + 4 <= n; i += 4) {
                        uint32_t v;
                        memcpy(&v, buf + i, 4);
                        if (v == pat) { printf("%llx\n", (unsigned long long)(a + i)); hitc++; }
                    }
                } else {
                    fails++;
                }
                a += n;
            }
        }
        fclose(mf);
        free(buf);
        fprintf(stderr, "scan4 regions=%d bytes=%llu hits=%d fails=%d\n", nreg, total, hitc, fails);
        return 0;
    }
    if (!strcmp(argv[1], "scan2")) {
        // 设备端 2 字节扫描: pclient scan2 <pid> <val(0xhex|dec)> [chunk-mb]，按 2 字节对齐找 uint16
        if (argc < 4) { fprintf(stderr, "scan2 needs pid value\n"); return 1; }
        int pid = atoi(argv[2]);
        uint16_t pat = (uint16_t)strtoull(argv[3], 0, 0);
        size_t chunk = 16u << 20;
        if (argc >= 5) {
            unsigned long mb = strtoul(argv[4], 0, 10);
            if (mb >= 1 && mb <= 64) chunk = (size_t)mb << 20;
        }
        char path[64];
        snprintf(path, sizeof(path), "/proc/%d/maps", pid);
        FILE *mf = fopen(path, "r");
        if (!mf) { fprintf(stderr, "open %s failed: %s\n", path, strerror(errno)); return 2; }
        unsigned char *buf = malloc(chunk);
        if (!buf) { fprintf(stderr, "malloc failed\n"); fclose(mf); return 1; }
        int nreg = 0, hitc = 0, fails = 0;
        unsigned long long total = 0;
        char line[1024];
        printf("#scan2-v1\n");
        fflush(stdout);
        while (fgets(line, sizeof(line), mf)) {
            unsigned long long s = 0, e = 0;
            char perms[16] = {0};
            if (sscanf(line, "%llx-%llx %15s", &s, &e, perms) != 3) continue;
            if (strncmp(perms, "rw", 2) != 0) continue;
            if (!strstr(line, "scudo:primary")) continue;
            if (e <= s) continue;
            nreg++;
            for (unsigned long long a = s; a < e; ) {
                size_t n = (size_t)((e - a < (unsigned long long)chunk) ? (e - a) : (unsigned long long)chunk);
                struct memreq q = { pid, 0, (uint64_t)a, (uint64_t)(uintptr_t)buf, (uint64_t)n, 0 };
                int r = ioctl(fd, IOCTL_READ, &q);
                if (r == 0) {
                    total += n;
                    for (size_t i = 0; i + 2 <= n; i += 2) {
                        uint16_t v;
                        memcpy(&v, buf + i, 2);
                        if (v == pat) { printf("%llx\n", (unsigned long long)(a + i)); hitc++; }
                    }
                } else {
                    fails++;
                }
                a += n;
            }
        }
        fclose(mf);
        free(buf);
        fprintf(stderr, "scan2 regions=%d bytes=%llu hits=%d fails=%d\n", nreg, total, hitc, fails);
        return 0;
    }
    if (!strcmp(argv[1], "scan4all")) {
        // 设备端 4 字节扫描（所有 rw 段，不限 scudo）：pclient scan4all <pid> <val>
        if (argc < 4) { fprintf(stderr, "scan4all needs pid value\n"); return 1; }
        int pid = atoi(argv[2]);
        uint32_t pat = (uint32_t)strtoull(argv[3], 0, 0);
        size_t chunk = 16u << 20;
        char path[64];
        snprintf(path, sizeof(path), "/proc/%d/maps", pid);
        FILE *mf = fopen(path, "r");
        if (!mf) { fprintf(stderr, "open %s failed: %s\n", path, strerror(errno)); return 2; }
        unsigned char *buf = malloc(chunk);
        if (!buf) { fprintf(stderr, "malloc failed\n"); fclose(mf); return 1; }
        int nreg = 0, hitc = 0, fails = 0;
        unsigned long long total = 0;
        char line[1024];
        printf("#scan4all-v1\n");
        fflush(stdout);
        while (fgets(line, sizeof(line), mf)) {
            unsigned long long s = 0, e = 0;
            char perms[16] = {0};
            if (sscanf(line, "%llx-%llx %15s", &s, &e, perms) != 3) continue;
            if (strncmp(perms, "rw", 2) != 0) continue;
            if (e <= s) continue;
            nreg++;
            for (unsigned long long a = s; a < e; ) {
                size_t n = (size_t)((e - a < (unsigned long long)chunk) ? (e - a) : (unsigned long long)chunk);
                struct memreq q = { pid, 0, (uint64_t)a, (uint64_t)(uintptr_t)buf, (uint64_t)n, 0 };
                int r = ioctl(fd, IOCTL_READ, &q);
                if (r == 0) {
                    total += n;
                    for (size_t i = 0; i + 4 <= n; i += 4) {
                        uint32_t v;
                        memcpy(&v, buf + i, 4);
                        if (v == pat) { printf("%llx\n", (unsigned long long)(a + i)); hitc++; }
                    }
                } else {
                    fails++;
                }
                a += n;
            }
        }
        fclose(mf);
        free(buf);
        fprintf(stderr, "scan4all regions=%d bytes=%llu hits=%d fails=%d\n", nreg, total, hitc, fails);
        return 0;
    }
    if (!strcmp(argv[1], "scanany")) {
        // 设备端 4 字节扫描（任意字节对齐，所有 rw 段）：pclient scanany <pid> <val>
        if (argc < 4) { fprintf(stderr, "scanany needs pid value\n"); return 1; }
        int pid = atoi(argv[2]);
        uint32_t pat = (uint32_t)strtoull(argv[3], 0, 0);
        size_t chunk = 16u << 20;
        char path[64];
        snprintf(path, sizeof(path), "/proc/%d/maps", pid);
        FILE *mf = fopen(path, "r");
        if (!mf) { fprintf(stderr, "open %s failed: %s\n", path, strerror(errno)); return 2; }
        unsigned char *buf = malloc(chunk);
        if (!buf) { fprintf(stderr, "malloc failed\n"); fclose(mf); return 1; }
        int nreg = 0, hitc = 0, fails = 0;
        unsigned long long total = 0;
        char line[1024];
        printf("#scanany-v1\n");
        fflush(stdout);
        while (fgets(line, sizeof(line), mf)) {
            unsigned long long s = 0, e = 0;
            char perms[16] = {0};
            if (sscanf(line, "%llx-%llx %15s", &s, &e, perms) != 3) continue;
            if (strncmp(perms, "rw", 2) != 0) continue;
            if (e <= s) continue;
            nreg++;
            for (unsigned long long a = s; a < e; ) {
                size_t n = (size_t)((e - a < (unsigned long long)chunk) ? (e - a) : (unsigned long long)chunk);
                struct memreq q = { pid, 0, (uint64_t)a, (uint64_t)(uintptr_t)buf, (uint64_t)n, 0 };
                int r = ioctl(fd, IOCTL_READ, &q);
                if (r == 0) {
                    total += n;
                    for (size_t i = 0; i + 4 <= n; i += 1) {
                        uint32_t v;
                        memcpy(&v, buf + i, 4);
                        if (v == pat) { printf("%llx\n", (unsigned long long)(a + i)); hitc++; }
                    }
                } else {
                    fails++;
                }
                a += n;
            }
        }
        fclose(mf);
        free(buf);
        fprintf(stderr, "scanany regions=%d bytes=%llu hits=%d fails=%d\n", nreg, total, hitc, fails);
        return 0;
    }
    if (!strcmp(argv[1], "batch")) {
        // 批量读: stdin 每行 "<addr-hex> <size-hex>"；每条请求输出一行十六进制数据，失败输出 "-"。
        if (argc < 3) { fprintf(stderr, "batch needs pid\n"); return 1; }
        int pid = atoi(argv[2]);
        char line[128];
        while (fgets(line, sizeof(line), stdin)) {
            unsigned long long a = 0; unsigned long sz = 0;
            if (sscanf(line, "%llx %lx", &a, &sz) != 2) continue;
            if (sz == 0 || sz > (64u << 20)) continue;
            void *b = malloc(sz);
            if (!b) { printf("-\n"); fflush(stdout); continue; }
            struct memreq q = { pid, 0, (uint64_t)a, (uint64_t)(uintptr_t)b, (uint64_t)sz, 0 };
            int r = ioctl(fd, IOCTL_READ, &q);
            if (r != 0) {
                printf("-\n");
            } else {
                unsigned char *p = (unsigned char *)b;
                for (unsigned long i = 0; i < sz; i++) printf("%02x", p[i]);
                printf("\n");
            }
            fflush(stdout);
            free(b);
        }
        return 0;
    }
    fprintf(stderr, "unknown command\n");
    return 1;
}
