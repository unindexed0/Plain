#include <assert.h>
/* Direct deterministic check of the production per-peer queue, not a networking simulator. */
#include "../runtime/web.c"

int main(void){
    WsPeer *from=&ws_peers[0],*slow=&ws_peers[1],*quick=&ws_peers[2],*other=&ws_peers[3];
    *from=(WsPeer){.used=1,.room="/ws/one"};
    *slow=(WsPeer){.used=1,.room="/ws/one",.account=1};
    *quick=(WsPeer){.used=1,.room="/ws/one",.visitor=9};
    *other=(WsPeer){.used=1,.room="/ws/two"};
    for(unsigned i=0;i<=WS_QUEUE;i++){
        unsigned char input[]={(unsigned char)('0'+i)};
        ws_deliver(from,1,input,sizeof input);
        input[0]='X';
        assert(quick->size==1&&quick->queue[quick->head].data[0]=='0'+i);
        quick->head=(quick->head+1)%WS_QUEUE;quick->size--;
        assert(!other->size&&!from->size);
    }
    assert(slow->closing==1013&&!slow->size&&!quick->closing);
    ws_revoke(9,0);
    assert(quick->closing==1008&&!other->closing);
    assert(ws_key("dGhlIHNhbXBsZSBub25jZQ==")&&!ws_key("dGhlIHNhbXBsZSBub25jZR=="));
    puts("bounded queue, copied payload, slow-peer isolation, room and visitor ownership");
}
