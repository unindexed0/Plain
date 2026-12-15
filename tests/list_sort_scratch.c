#include <assert.h>
#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include "../runtime/plain_rt.h"

extern void pl_init(int, char **);
extern void pl_list_sort(List *, const char *, int32_t);
extern void pl_list_sort_by(List *, List *, const char *, int32_t);
extern void *__real_pl_alloc(int64_t);
extern char *__real_pl_alloc_text(size_t);

static unsigned scanned, atomic;
static size_t allocated_bytes;
static int record;

void *__wrap_pl_alloc(int64_t n) {
    if (record) { scanned++; allocated_bytes += (size_t)n; }
    return __real_pl_alloc(n);
}

char *__wrap_pl_alloc_text(size_t n) {
    if (record) { atomic++; allocated_bytes += n; }
    return __real_pl_alloc_text(n);
}

static void measure(List *list, const char *desc, int down, unsigned scans, unsigned atoms) {
    int64_t *items = list->items;
    int64_t n = list->len, cap = list->cap;
    scanned = atomic = 0;
    allocated_bytes = 0;
    record = 1;
    pl_list_sort(list, desc, down);
    record = 0;
    assert(list->items == items && list->len == n && list->cap == cap);
    assert(scanned == scans && atomic == atoms);
    assert(allocated_bytes == (scans + atoms) * (size_t)n * sizeof *items);
}

static void print_words(const char *label, const int64_t *v, size_t n) {
    printf("%s", label);
    for (size_t i=0;i<n;i++) printf(" %016" PRIx64, (uint64_t)v[i]);
    puts("");
}

int main(int argc, char **argv) {
    pl_init(argc,argv);
    int before = argc>1 && !strcmp(argv[1],"baseline");
    int64_t ints[] = {0, INT64_MAX, -1, INT64_MIN, 3, -4, 0, 4};
    List i = {.items=ints,.len=8,.cap=8,.plain=1};
    measure(&i,"i",1,0,before ? 3 : 1);
    for (int j=1;j<8;j++) assert(ints[j-1]>=ints[j]);
    print_words("integers",ints,8);

    /* Ties are observable as sign bits and distinct pointer identities. */
    int64_t zeros[] = {0, INT64_MIN, 0, INT64_MIN, 0};
    List z = {.items=zeros,.len=5,.cap=5,.plain=1};
    measure(&z,"f",1,0,before ? 3 : 1);
    for (int j=0;j<5;j++) assert(zeros[j]==(j%2 ? INT64_MIN : 0));

    char text[23][8];
    int64_t refs[23];
    for (int j=0;j<23;j++) {
        text[j][0]=(char)('a'+j%3);
        text[j][1]=0;
        refs[j]=(intptr_t)text[j];
    }
    List s={.items=refs,.len=23,.cap=23,.plain=0};
    measure(&s,"s",1,1,before ? 2 : 0);
    int at=0;
    for (int k=2;k>=0;k--) for (int j=k;j<23;j+=3)
        assert(refs[at++]==(intptr_t)text[j]);

    /* Keep old descending merge grouping, even for non-total NaN comparisons. */
    const uint64_t adversarial[]={
        UINT64_C(0x3ff0000000000000),UINT64_C(0x7ff8000000000001),UINT64_C(0x4000000000000000),
        UINT64_C(0xbff0000000000000),UINT64_C(0x8000000000000000),UINT64_C(0x0000000000000000),
        UINT64_C(0x7ff8000000000002),UINT64_C(0x7ff0000000000000),UINT64_C(0xfff0000000000000)
    };
    for (unsigned n=2;n<=33;n++) {
        int64_t bits[33];
        for (unsigned j=0;j<n;j++) memcpy(&bits[j],&adversarial[(j*5+n)%9],sizeof bits[j]);
        List f={.items=bits,.len=n,.cap=n,.plain=1};
        measure(&f,"f",1,0,before ? 3 : 1);
        print_words("decimals",bits,n);
    }
    measure(&i,"i",0,0,1);
    for (int j=1;j<8;j++) assert(ints[j-1]<=ints[j]);
    print_words("ascending",ints,8);

    int64_t data[]={8,9,10,11}, weights[]={1,2,1,2};
    List values={.items=data,.len=4,.cap=4,.plain=1}, keys={.items=weights,.len=4,.cap=4,.plain=1};
    scanned=atomic=0;
    record=1;
    pl_list_sort_by(&values,&keys,"i",1);
    record=0;
    assert(!scanned && atomic==3 && data[0]==9 && data[1]==11 && data[2]==8 && data[3]==10);

    List empty={0}, single={.items=ints,.len=1,.cap=8,.plain=1};
    measure(&empty,"i",1,0,0);
    measure(&single,"i",1,0,0);
}
