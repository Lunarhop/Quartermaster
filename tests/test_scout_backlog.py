"""Offline native checks for experimental batch backpressure and record age."""

from pathlib import Path
import shutil
import subprocess

import pytest


def test_backlog_atomicity_wrap_retry_epochs_and_age(tmp_path):
    cc = shutil.which("cc") or shutil.which("gcc")
    if not cc:
        pytest.skip("A native C compiler is required")
    main = Path(__file__).resolve().parents[1] / "firmware/quartermaster-node/main"
    source = tmp_path / "backlog.c"
    source.write_text(r'''
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include "scout_backlog.h"
#include "proto.h"

static scout_backlog_t queue;
static scout_batch_t batch, second;
static char line[241], out[241], expected[241];

static size_t native(char *dest,const char *body) {
    return (size_t)snprintf(dest,241,"@%s*%02X\n",body,proto_xor(body,strlen(body)));
}
static void age(const char *body,uint32_t elapsed,const char *answer) {
    size_t n=native(line,body), wanted=native(expected,answer);
    int got=scout_record_age(out,sizeof(out),line,n,elapsed);
    assert(got==(int)wanted && !memcmp(out,expected,wanted+1));
}
static void queue_checks(void) {
    scout_backlog_init(&queue);
    for(unsigned cycle=0;cycle<1000;cycle++) {
        batch.used=0;
        for(unsigned i=0;i<20;i++) {
            size_t n=1+(cycle*7+i*13)%240;
            memset(line,'A'+i,n);
            assert(scout_batch_add(&batch,line,n,UINT32_MAX-cycle,7));
        }
        assert(scout_backlog_push(&queue,&batch));
        scout_record_t before,after;
        assert(scout_backlog_peek(&queue,&before));
        size_t used=queue.used;
        second.used=SCOUT_BACKLOG_BYTES;
        assert(!scout_backlog_push(&queue,&second) && queue.used==used);
        assert(scout_backlog_peek(&queue,&after));
        assert(before.size==after.size && before.ticket==after.ticket &&
               !memcmp(before.line,after.line,before.size));
        for(unsigned i=0;i<20;i++) {
            assert(scout_backlog_peek(&queue,&after));
            assert(after.size==1+(cycle*7+i*13)%240 && after.at==UINT32_MAX-cycle && after.epoch==7);
            for(size_t j=0;j<after.size;j++) assert(after.line[j]==(char)('A'+i));
            assert(!scout_backlog_pop(&queue,after.ticket+1));
            assert(scout_backlog_pop(&queue,after.ticket));
            assert(!scout_backlog_pop(&queue,after.ticket));
        }
        assert(!scout_backlog_peek(&queue,&after) && scout_backlog_space(&queue)==8192);
    }
    batch.used=0;
    assert(scout_batch_add(&batch,"abc",3,123,9));
    assert(scout_batch_add(&batch,"def",3,456,9));
    second=batch;
    second.bytes[SCOUT_RECORD_HEADER+3]=255; /* Corrupt final length: accept none. */
    assert(!scout_backlog_push(&queue,&second) && !queue.used);
    assert(scout_backlog_push(&queue,&batch));
    scout_record_t record;
    assert(scout_backlog_peek(&queue,&record));
    assert(scout_backlog_clear(&queue)==2 && !queue.used);
    assert(scout_backlog_push(&queue,&batch));
    assert(!scout_backlog_pop(&queue,record.ticket)); /* Old-session consumer cannot remove a new head. */
    assert(scout_backlog_clear(&queue)==2);
    batch.used=0;
    assert(!scout_batch_add(&batch,"x",1,0,0));
    assert(!scout_batch_add(&batch,line,241,0,1));
    for(unsigned i=0;i<1000;i++) {
        size_t n=1+(i*17)%240;memset(line,'x',n);
        assert(scout_backlog_push_one(&queue,line,n,i,9));
        assert(scout_backlog_peek(&queue,&record)&&record.at==i&&record.size==n&&record.epoch==9);
        assert(!memcmp(record.line,line,n));
        assert(scout_backlog_pop(&queue,record.ticket));
    }
    assert(!scout_backlog_push_one(&queue,line,241,0,9));
    assert(!scout_backlog_push_one(&queue,line,10,0,0));
}
static void age_checks(void) {
    age("W,1,20,AA:BB:CC:DD:EE:00,-50,36,5180,3,4,4,1c,4869",30,
        "W,1,50,AA:BB:CC:DD:EE:00,-50,36,5180,3,4,4,1c,4869");
    age("B,8,900,00:11:22:33:44:55,1,-60,00,004c,",1100,
        "B,8,2000,00:11:22:33:44:55,1,-60,00,004c,");
    age("R,aabbccddeeff,@W,8,9,AA:BB:CC:DD:EE:00,-50,36,5180,3,4,4,1c,",5000,
        "R,aabbccddeeff,@W,8,5009,AA:BB:CC:DD:EE:00,-50,36,5180,3,4,4,1c,");
    age("R,aabbccddeeff,@B,8,4294967290,00:11:22:33:44:55,1,-60,00,,",10,
        "R,aabbccddeeff,@B,8,4294967295,00:11:22:33:44:55,1,-60,00,,");
    age("H,1,aabbccddeeff,example,1.2,4,0,scout-c5,wifi5,01,0,idle",999,
        "H,1,aabbccddeeff,example,1.2,4,0,scout-c5,wifi5,01,0,idle");
    const char *bad[]={"W,1,x,rest","W,1,0001,rest","W,1,4294967296,rest",
                       "W,1,1","R,AABBCCDDEEFF,@W,1,1,rest","R,aabbccddeeff,@R,1,1,rest"};
    for(unsigned i=0;i<sizeof(bad)/sizeof(*bad);i++) {
        size_t n=native(line,bad[i]); assert(scout_record_age(out,sizeof(out),line,n,1)<0);
    }
    size_t n=native(line,"W,1,1,rest");
    assert(scout_record_age(out,sizeof(out),line,n,UINT32_MAX)<0);
    assert(scout_record_age(out,8,line,n,1)<0);
    line[n-2]^=1;
    assert(scout_record_age(out,sizeof(out),line,n,1)<0);
}
int main(void) {queue_checks();age_checks();return 0;}
''')
    binary = tmp_path / "backlog"
    subprocess.run([cc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined",
                    "-I", str(main), str(source), str(main / "scout_backlog.c"), str(main / "proto.c"),
                    "-o", str(binary)], check=True, capture_output=True, text=True)
    subprocess.run([str(binary)], check=True, capture_output=True, text=True, timeout=30)
