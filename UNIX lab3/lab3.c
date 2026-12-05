// Output: lab3

#define _POSIX_C_SOURCE 200809L

#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <unistd.h>

typedef struct {
    uint32_t h[5];
    uint64_t len;
    unsigned char buf[64];
    size_t used;
} Sha1;

typedef struct {
    char *path;
    dev_t dev;
    ino_t ino;
    off_t size;
    unsigned char hash[20];
} FileEntry;

typedef struct {
    FileEntry *items;
    size_t len;
    size_t cap;
} FileList;

static uint32_t rol32(uint32_t v, unsigned n)
{
    return (v << n) | (v >> (32 - n));
}

static void sha1_block(Sha1 *s, const unsigned char *p)
{
    uint32_t w[80];
    uint32_t a, b, c, d, e;
    int i;

    for (i = 0; i < 16; i++) {
        w[i] = ((uint32_t)p[4 * i] << 24) |
               ((uint32_t)p[4 * i + 1] << 16) |
               ((uint32_t)p[4 * i + 2] << 8) |
               (uint32_t)p[4 * i + 3];
    }
    for (i = 16; i < 80; i++) {
        w[i] = rol32(w[i - 3] ^ w[i - 8] ^ w[i - 14] ^ w[i - 16], 1);
    }

    a = s->h[0];
    b = s->h[1];
    c = s->h[2];
    d = s->h[3];
    e = s->h[4];

    for (i = 0; i < 80; i++) {
        uint32_t f, k, t;
        if (i < 20) {
            f = (b & c) | (~b & d);
            k = 0x5A827999u;
        } else if (i < 40) {
            f = b ^ c ^ d;
            k = 0x6ED9EBA1u;
        } else if (i < 60) {
            f = (b & c) | (b & d) | (c & d);
            k = 0x8F1BBCDCu;
        } else {
            f = b ^ c ^ d;
            k = 0xCA62C1D6u;
        }
        t = rol32(a, 5) + f + e + k + w[i];
        e = d;
        d = c;
        c = rol32(b, 30);
        b = a;
        a = t;
    }

    s->h[0] += a;
    s->h[1] += b;
    s->h[2] += c;
    s->h[3] += d;
    s->h[4] += e;
}

static void sha1_init(Sha1 *s)
{
    s->h[0] = 0x67452301u;
    s->h[1] = 0xEFCDAB89u;
    s->h[2] = 0x98BADCFEu;
    s->h[3] = 0x10325476u;
    s->h[4] = 0xC3D2E1F0u;
    s->len = 0;
    s->used = 0;
}

static void sha1_update(Sha1 *s, const unsigned char *p, size_t n)
{
    s->len += n;

    if (s->used > 0) {
        size_t take = 64 - s->used;
        if (take > n) {
            take = n;
        }
        memcpy(s->buf + s->used, p, take);
        s->used += take;
        p += take;
        n -= take;
        if (s->used == 64) {
            sha1_block(s, s->buf);
            s->used = 0;
        }
    }

    while (n >= 64) {
        sha1_block(s, p);
        p += 64;
        n -= 64;
    }

    if (n > 0) {
        memcpy(s->buf, p, n);
        s->used = n;
    }
}

static void sha1_final(Sha1 *s, unsigned char out[20])
{
    uint64_t bits = s->len * 8;
    unsigned char pad = 0x80;
    unsigned char zero = 0;
    unsigned char lenbuf[8];
    int i;

    sha1_update(s, &pad, 1);
    while (s->used != 56) {
        sha1_update(s, &zero, 1);
    }
    for (i = 0; i < 8; i++) {
        lenbuf[i] = (unsigned char)(bits >> (56 - 8 * i));
    }
    sha1_update(s, lenbuf, 8);

    for (i = 0; i < 5; i++) {
        out[4 * i] = (unsigned char)(s->h[i] >> 24);
        out[4 * i + 1] = (unsigned char)(s->h[i] >> 16);
        out[4 * i + 2] = (unsigned char)(s->h[i] >> 8);
        out[4 * i + 3] = (unsigned char)s->h[i];
    }
}

static int hash_file(const char *path, unsigned char out[20])
{
    int fd;
    Sha1 s;
    unsigned char buf[65536];
    int ok = 1;

    fd = open(path, O_RDONLY);
    if (fd < 0) {
        return -1;
    }

    sha1_init(&s);
    for (;;) {
        ssize_t n = read(fd, buf, sizeof buf);
        if (n < 0) {
            if (errno == EINTR) {
                continue;
            }
            ok = 0;
            break;
        }
        if (n == 0) {
            break;
        }
        sha1_update(&s, buf, (size_t)n);
    }
    close(fd);

    if (!ok) {
        return -1;
    }
    sha1_final(&s, out);
    return 0;
}

static char *join_path(const char *dir, const char *name)
{
    size_t dlen = strlen(dir);
    size_t nlen = strlen(name);
    int slash = (dlen > 0 && dir[dlen - 1] == '/');
    char *res = malloc(dlen + nlen + 2);

    if (res == NULL) {
        return NULL;
    }

    memcpy(res, dir, dlen);
    if (!slash) {
        res[dlen++] = '/';
    }
    memcpy(res + dlen, name, nlen + 1);
    return res;
}

static int list_add(FileList *list, FileEntry entry)
{
    if (list->len == list->cap) {
        size_t newcap = list->cap == 0 ? 64 : list->cap * 2;
        FileEntry *items = realloc(list->items, newcap * sizeof *items);
        if (items == NULL) {
            return -1;
        }
        list->items = items;
        list->cap = newcap;
    }
    list->items[list->len++] = entry;
    return 0;
}

static void walk(const char *dir, FileList *list, int *errors)
{
    DIR *d = opendir(dir);
    struct dirent *de;

    if (d == NULL) {
        fprintf(stderr, "не удалось открыть каталог %s: %s\n", dir, strerror(errno));
        (*errors)++;
        return;
    }

    while ((de = readdir(d)) != NULL) {
        char *path;
        struct stat st;

        if (strcmp(de->d_name, ".") == 0 || strcmp(de->d_name, "..") == 0) {
            continue;
        }

        path = join_path(dir, de->d_name);
        if (path == NULL) {
            fprintf(stderr, "не хватило памяти\n");
            (*errors)++;
            break;
        }

        if (lstat(path, &st) != 0) {
            fprintf(stderr, "не удалось прочитать %s: %s\n", path, strerror(errno));
            (*errors)++;
            free(path);
            continue;
        }

        if (S_ISDIR(st.st_mode)) {
            walk(path, list, errors);
            free(path);
        } else if (S_ISREG(st.st_mode)) {
            FileEntry entry;
            entry.path = path;
            entry.dev = st.st_dev;
            entry.ino = st.st_ino;
            entry.size = st.st_size;
            if (hash_file(path, entry.hash) != 0) {
                fprintf(stderr, "не удалось прочитать файл %s: %s\n", path, strerror(errno));
                (*errors)++;
                free(path);
            } else if (list_add(list, entry) != 0) {
                fprintf(stderr, "не хватило памяти\n");
                (*errors)++;
                free(path);
                break;
            }
        } else {
            free(path);
        }
    }

    closedir(d);
}

static int same_content(const FileEntry *a, const FileEntry *b)
{
    return a->dev == b->dev &&
           a->size == b->size &&
           memcmp(a->hash, b->hash, sizeof a->hash) == 0;
}

static int cmp_entry(const void *pa, const void *pb)
{
    const FileEntry *a = pa;
    const FileEntry *b = pb;

    if (a->dev != b->dev) {
        return a->dev < b->dev ? -1 : 1;
    }
    if (a->size != b->size) {
        return a->size < b->size ? -1 : 1;
    }
    return memcmp(a->hash, b->hash, sizeof a->hash);
}

static int make_link(const FileEntry *kept, const FileEntry *dup)
{
    size_t n = strlen(dup->path) + 32;
    char *tmp = malloc(n);

    if (tmp == NULL) {
        fprintf(stderr, "не хватило памяти\n");
        return -1;
    }

    snprintf(tmp, n, "%s.lab3tmp.%ld", dup->path, (long)getpid());
    unlink(tmp);

    if (link(kept->path, tmp) != 0) {
        fprintf(stderr, "не удалось создать ссылку на %s: %s\n", kept->path, strerror(errno));
        free(tmp);
        return -1;
    }

    if (rename(tmp, dup->path) != 0) {
        fprintf(stderr, "не удалось заменить %s: %s\n", dup->path, strerror(errno));
        unlink(tmp);
        free(tmp);
        return -1;
    }

    free(tmp);
    printf("ссылка: %s -> %s\n", dup->path, kept->path);
    return 0;
}

int main(int argc, char **argv)
{
    struct stat st;
    FileList list;
    size_t i;
    int errors = 0;
    int links = 0;

    if (argc != 2) {
        fprintf(stderr, "Использование: %s <каталог>\n", argv[0]);
        return 1;
    }

    if (stat(argv[1], &st) != 0 || !S_ISDIR(st.st_mode)) {
        fprintf(stderr, "Не каталог: %s\n", argv[1]);
        return 2;
    }

    list.items = NULL;
    list.len = 0;
    list.cap = 0;

    walk(argv[1], &list, &errors);

    if (list.len > 1) {
        qsort(list.items, list.len, sizeof *list.items, cmp_entry);
    }

    i = 0;
    while (i < list.len) {
        size_t j = i + 1;
        FileEntry *kept = &list.items[i];

        while (j < list.len && same_content(kept, &list.items[j])) {
            j++;
        }

        for (size_t k = i + 1; k < j; k++) {
            FileEntry *dup = &list.items[k];
            if (dup->ino == kept->ino) {
                continue;
            }
            if (make_link(kept, dup) == 0) {
                links++;
            } else {
                errors++;
            }
        }
        i = j;
    }

    printf("просканировано файлов: %zu\n", list.len);
    printf("создано жёстких ссылок: %d\n", links);
    if (errors > 0) {
        printf("ошибок: %d\n", errors);
    }

    for (i = 0; i < list.len; i++) {
        free(list.items[i].path);
    }
    free(list.items);

    return errors > 0 ? 3 : 0;
}
