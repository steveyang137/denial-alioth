// SPDX-License-Identifier: GPL-2.0-only
// Host simulation. Compile with the protocol part of alioth_sahara.c.
#include <assert.h>
#include <errno.h>
#include <stdint.h>
#include <stdbool.h>
#include <string.h>
#include <stddef.h>
#include <endian.h>

typedef uint8_t u8;
typedef uint32_t u32;
typedef uint64_t u64;
struct firmware { const u8 *data; size_t size; };
struct mhi_device { int dev; };
struct work_struct { int unused; };
#define ARRAY_SIZE(a) (sizeof(a)/sizeof((a)[0]))
#define U64_MAX UINT64_MAX
#define SZ_64M (64U << 20)
#define BIT_ULL(n) (1ULL << (n))
#define min(a,b) ((a) < (b) ? (a) : (b))
#define min_t(t,a,b) min((t)(a), (t)(b))
#define container_of(p, t, field) ((t *)((u8 *)(p) - offsetof(t, field)))
#define dev_warn_ratelimited(dev, ...) ((void)0)
#define MHI_EOT 1
#define DMA_TO_DEVICE 1
#define DMA_FROM_DEVICE 2
static u8 fwdata[160000], buf[65535];
static const struct firmware fake = {fwdata, sizeof(fwdata)};
static int missing, queued, fail_queue, requests, released, relaxed;
static int request_firmware_direct(const struct firmware **fw, const char *name, int *dev)
{
    assert(dev && !strcmp(name,"qcom/sdx55m/apps.mbn"));
    requests++;
    if (missing)
        return -ENOENT;
    *fw = &fake;
    return 0;
}
static void release_firmware(const struct firmware *fw)
{
    if (fw) {
        assert(fw == &fake);
        released++;
    }
}
static void pm_relax(int *dev) { assert(dev); relaxed++; }
static void memzero_explicit(void *p, size_t n) { memset(p,0,n); }
static u32 get_unaligned_le32(const void *p) { u32 x; memcpy(&x,p,4); return le32toh(x); }
static u64 get_unaligned_le64(const void *p) { u64 x; memcpy(&x,p,8); return le64toh(x); }
static void put_unaligned_le32(u32 x, void *p) { x = htole32(x); memcpy(p,&x,4); }
static void put_unaligned_le64(u64 x, void *p) { x = htole64(x); memcpy(p,&x,8); }
static int mhi_queue_buf(struct mhi_device *m, int dir, u8 *p, size_t len, int flags)
{
    assert(m && p==buf && len>0 && len<=sizeof(buf) && flags==MHI_EOT);
    queued = dir==DMA_TO_DEVICE ? (int)len : -(int)len;
    return fail_queue ? -EIO : 0;
}
#include "protocol.inc"

static struct mhi_device dev;
static struct alioth_sahara s;
static void init(bool sync)
{
    memset(&s,0,sizeof(s));
    s.buf = buf;
    s.sync = sync;
    s.mdev = &dev;
    queued = 0;
}
static void receive(u32 cmd, size_t size)
{
    header(buf,cmd,size);
    s.tx = false;
    s.count = size;
}
static int hello(u32 mode)
{
    receive(HELLO,48);
    put_unaligned_le32(2,buf+8);
    put_unaligned_le32(mode,buf+20);
    return next_packet(&s);
}
static void request(u32 id, u32 off, u32 len)
{
    receive(READ_DATA,20);
    put_unaligned_le32(id,buf+8);
    put_unaligned_le32(off,buf+12);
    put_unaligned_le32(len,buf+16);
}
static void test_image(void)
{
    for (size_t i=0; i<sizeof(fwdata); i++)
        fwdata[i] = (i*29 + 3) & 255;
    init(false);
    request(6,0,1);
    assert(next_packet(&s)==-EPROTO && requests==0);
    assert(hello(2)==-EPROTO);
    assert(hello(3)==48 && s.state==COMMAND);
    receive(CMD_READY,8);
    assert(next_packet(&s)==12 && get_unaligned_le32(buf)==SWITCH_MODE);
    assert(hello(0)==48 && get_unaligned_le32(buf)==HELLO_RESP);
    assert(get_unaligned_le32(buf+20)==0);
    request(0xffff,0,5);
    assert(next_packet(&s)==-EINVAL && !requests);
    request(6,0,0);
    assert(next_packet(&s)==-EINVAL && !requests);
    request(6,11,150000);
    int n = next_packet(&s);
    for (int off=11; off<150011;) {
        assert(n==min(65535,150011-off));
        assert(!memcmp(buf,fwdata+off,n));
        off+=n;
        s.tx=true;
        n=next_packet(&s);
    }
    assert(n==0 && s.left==0 && requests==1);
    request(8,0,32);
    assert(next_packet(&s)==-EINVAL && requests==1);
    request(6,UINT32_MAX,32);
    assert(next_packet(&s)==-ERANGE);
    request(6,3,UINT32_MAX);
    assert(next_packet(&s)==-ERANGE);
    request(6,sizeof(fwdata)-1,2);
    assert(next_packet(&s)==-ERANGE);
    request(6,sizeof(fwdata)-1,1);
    assert(next_packet(&s)==1 && buf[0]==fwdata[sizeof(fwdata)-1]);
    receive(END_IMAGE,16);
    put_unaligned_le32(8,buf+8);
    assert(next_packet(&s)==-EPROTO && !released);
    put_unaligned_le32(6,buf+8);
    assert(next_packet(&s)==8 && get_unaligned_le32(buf)==DONE && released==1);
    receive(RESET_RESP,8);
    assert(next_packet(&s)==-EPROTO);
    receive(DONE_RESP,12);
    assert(next_packet(&s)==0 && s.state==IDLE);
    missing=1;
    assert(hello(0)==48);
    request(6,0,1);
    assert(next_packet(&s)==8 && get_unaligned_le32(buf)==RESET && !s.fw);
    missing=0;
    receive(RESET_RESP,8);
    assert(!next_packet(&s));
}
static void begin_sync(bool wide, u64 base, u64 len)
{
    receive(wide?MEMORY_DEBUG64:MEMORY_DEBUG, wide?24:16);
    if (wide) {
        put_unaligned_le64(base,buf+8);
        put_unaligned_le64(len,buf+16);
    } else {
        put_unaligned_le32(base,buf+8);
        put_unaligned_le32(len,buf+12);
    }
}
static void test_sync(bool wide)
{
    init(true);
    assert(hello(0)==48 && get_unaligned_le32(buf+20)==2);
    request(6,0,1);
    assert(next_packet(&s)==-EPROTO);
    int stride=wide?64:52;
    int reply=wide?24:16;
    u64 base=wide?0x100010000ULL:0x10000;
    begin_sync(wide,base,stride-1);
    assert(next_packet(&s)==-ERANGE);
    begin_sync(wide,base,65*stride);
    assert(next_packet(&s)==-ERANGE);
    begin_sync(wide,wide?UINT64_MAX:UINT32_MAX,stride);
    assert(next_packet(&s)==-ERANGE);
    begin_sync(wide,base,2*stride);
    assert(next_packet(&s)==reply);
    assert(get_unaligned_le32(buf)==(wide?MEMORY_READ64:MEMORY_READ));
    s.count=2*stride;
    memset(buf,0xa5,s.count);
    for (int i=0; i<2; i++) {
        u8 *p=buf+i*stride;
        u64 len=i?SYNC_CHUNK+1:16;
        if (wide) {
            put_unaligned_le64(base,p+8);
            put_unaligned_le64(len,p+16);
        } else {
            put_unaligned_le32(base,p+4);
            put_unaligned_le32(len,p+8);
        }
    }
    int lengths[]={8,8,SYNC_CHUNK,1};
    for (unsigned i=0; i<ARRAY_SIZE(lengths); i++) {
        assert(next_packet(&s)==reply && s.expected==(u32)lengths[i]);
        u64 address=wide?get_unaligned_le64(buf+8):get_unaligned_le32(buf+8);
        assert(address==base+(i==1?8:i==3?SYNC_CHUNK:0));
        for (size_t j=reply; j<s.count; j++)
            assert(buf[j]==0);
        s.count=lengths[i];
        memset(buf,0xa5,s.count);
    }
    assert(next_packet(&s)==8 && get_unaligned_le32(buf)==RESET);
    receive(RESET_RESP,8);
    assert(!next_packet(&s) && s.state==IDLE);
    assert(hello(2)==48);
    begin_sync(wide,base,stride);
    assert(next_packet(&s)==reply);
    s.count=16;
    assert(next_packet(&s)==-EPROTO);
    s.count=stride;
    memset(buf,0xff,s.count);
    assert(next_packet(&s)==-ERANGE);
}
static void test_errors(void)
{
    init(false);
    receive(HELLO,48);
    s.count=4;
    assert(next_packet(&s)==-EPROTO);
    s.count=47;
    assert(next_packet(&s)==-EPROTO);
    assert(hello(0)==48);
    begin_sync(false,3,52);
    assert(next_packet(&s)==-EPROTO);
    request(6,0,150000);
    sahara_work(&s.work);
    assert(queued==65535);
    s.status=-ENOTCONN;
    sahara_work(&s.work);
    assert(!s.fw && !s.left);
    for (size_t j=0; j<sizeof(buf); j++)
        assert(buf[j]==0);
    init(false);
    assert(hello(0)==48);
    fail_queue=1;
    request(6,0,50);
    sahara_work(&s.work);
    assert(!s.fw && !s.left && queued==50);
}
int main(void)
{
    test_image();
    test_sync(false);
    test_sync(true);
    assert(relaxed==2);
    test_errors();
    return 0;
}
