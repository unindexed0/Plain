/* Native loopback rooms. Socket owners never enter Plain rules or acquire visitor locks. */
enum { WS_CLIENTS=16, WS_QUEUE=8, WS_PAYLOAD=1024, WS_ROOM=192 };
typedef struct { unsigned short n; unsigned char op,data[WS_PAYLOAD]; } WsMessage;
typedef struct {
    int used,fd,closing,account;
    long long visitor;
    size_t head,size;
    char room[WS_ROOM],accept[29];
    WsMessage queue[WS_QUEUE];
} WsPeer;
static WsPeer ws_peers[WS_CLIENTS];
static pthread_mutex_t ws_mu=PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t ws_empty=PTHREAD_COND_INITIALIZER;
static int ws_stopping;

static uint32_t ws_rol(uint32_t x,unsigned n){return (x<<n)|(x>>(32-n));}
static const char ws_b64[]="ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
static int ws_key(const char *key){
    if(strlen(key)!=24||key[22]!='='||key[23]!='=')return 0;
    for(unsigned i=0;i<22;i++)if(!strchr(ws_b64,key[i]))return 0;
    return ((strchr(ws_b64,key[21])-ws_b64)&15)==0;
}
/* RFC 6455 SHA-1 framing; session authentication independently uses HMAC. */
static void ws_accept_key(char out[29],const char *key){
    unsigned char chunk[128]={0},digest[20];
    memcpy(chunk,key,24);memcpy(chunk+24,"258EAFA5-E914-47DA-95CA-C5AB0DC85B11",36);
    chunk[60]=0x80;chunk[126]=1;chunk[127]=0xe0;
    uint32_t h[5]={0x67452301,0xefcdab89,0x98badcfe,0x10325476,0xc3d2e1f0};
    for(unsigned block=0;block<2;block++){
        uint32_t w[80];
        for(unsigned i=0;i<16;i++){
            unsigned k=64*block+4*i;
            w[i]=((uint32_t)chunk[k]<<24)|((uint32_t)chunk[k+1]<<16)|((uint32_t)chunk[k+2]<<8)|chunk[k+3];
        }
        for(unsigned i=16;i<80;i++)w[i]=ws_rol(w[i-3]^w[i-8]^w[i-14]^w[i-16],1);
        uint32_t a=h[0],b=h[1],c=h[2],d=h[3],e=h[4];
        for(unsigned i=0;i<80;i++){
            uint32_t f,k;
            if(i<20){f=(b&c)|(~b&d);k=0x5a827999;}
            else if(i<40){f=b^c^d;k=0x6ed9eba1;}
            else if(i<60){f=(b&c)|(b&d)|(c&d);k=0x8f1bbcdc;}
            else{f=b^c^d;k=0xca62c1d6;}
            uint32_t t=ws_rol(a,5)+f+e+k+w[i];
            e=d;d=c;c=ws_rol(b,30);b=a;a=t;
        }
        h[0]+=a;h[1]+=b;h[2]+=c;h[3]+=d;h[4]+=e;
    }
    for(unsigned i=0;i<20;i++)digest[i]=(unsigned char)(h[i/4]>>(24-8*(i%4)));
    unsigned p=0;
    for(unsigned i=0;i<20;i+=3){
        unsigned a=digest[i],b=i+1<20?digest[i+1]:0,c=i+2<20?digest[i+2]:0;
        out[p++]=ws_b64[a>>2];out[p++]=ws_b64[((a&3)<<4)|(b>>4)];
        out[p++]=i+1<20?ws_b64[((b&15)<<2)|(c>>6)]:'=';
        out[p++]=i+2<20?ws_b64[c&63]:'=';
    }
    out[p]=0;
}
static int ws_token(const char *header,const char *word){
    while(*header){
        header+=strspn(header," \t,");
        size_t n=strcspn(header,","),k=n;
        while(k&&(header[k-1]==' '||header[k-1]=='\t'))k--;
        if(k==strlen(word)&&!strncasecmp(header,word,k))return 1;
        header+=n;
    }
    return 0;
}
static int ws_utf8(const unsigned char *p,size_t len){
    size_t i=0;
    while(i<len){
        unsigned c=p[i++],n,cp,min;
        if(c<0x80)continue;
        if(c>=0xc2&&c<=0xdf){n=1;cp=c&31;min=0x80;}
        else if(c>=0xe0&&c<=0xef){n=2;cp=c&15;min=0x800;}
        else if(c>=0xf0&&c<=0xf4){n=3;cp=c&7;min=0x10000;}
        else return 0;
        if(len-i<n)return 0;
        while(n--){c=p[i++];if((c&0xc0)!=0x80)return 0;cp=(cp<<6)|(c&63);}
        if(cp<min||cp>0x10ffff||(cp>=0xd800&&cp<=0xdfff))return 0;
    }
    return 1;
}
static void ws_cut(WsPeer *c,int code){
    if(!c->closing)c->closing=code;
    c->size=0;
}
static void ws_revoke(long long visitor,int protected_only){
    pthread_mutex_lock(&ws_mu);
    for(int i=0;i<WS_CLIENTS;i++){
        WsPeer *c=&ws_peers[i];
        if(c->used&&((visitor&&c->visitor==visitor)||(protected_only&&c->account)))ws_cut(c,1008);
    }
    pthread_mutex_unlock(&ws_mu);
}
static void ws_enqueue(WsPeer *c,unsigned op,const unsigned char *data,size_t n){
    if(c->closing)return;
    if(c->size==WS_QUEUE){ws_cut(c,1013);return;}
    WsMessage *m=&c->queue[(c->head+c->size++)%WS_QUEUE];
    m->op=op;m->n=(unsigned short)n;memcpy(m->data,data,n);
}
static void ws_deliver(WsPeer *from,unsigned op,const unsigned char *data,size_t n){
    pthread_mutex_lock(&ws_mu);
    if(!from->closing){
        if(op==9)ws_enqueue(from,10,data,n);
        else if(op==1)for(int i=0;i<WS_CLIENTS;i++){
            WsPeer *to=&ws_peers[i];
            if(to->used&&to!=from&&!strcmp(from->room,to->room))ws_enqueue(to,1,data,n);
        }
    }
    pthread_mutex_unlock(&ws_mu);
}
static size_t ws_frame(unsigned char *out,unsigned op,const unsigned char *data,size_t n){
    out[0]=0x80|op;size_t h=2;
    if(n<=125)out[1]=(unsigned char)n;
    else{out[1]=126;out[2]=(unsigned char)(n>>8);out[3]=(unsigned char)n;h=4;}
    memcpy(out+h,data,n);return h+n;
}
static int ws_write(int fd,const unsigned char *data,size_t n,double until){
    while(n){
        if(monotonic_seconds()>=until)return 0;
        ssize_t got=send(fd,data,n,MSG_NOSIGNAL);
        if(got>0){data+=got;n-=(size_t)got;continue;}
        if(got<0&&errno==EINTR)continue;
        if(got<0&&(errno==EAGAIN||errno==EWOULDBLOCK)){
            struct pollfd f={fd,POLLOUT,0};
            if(poll(&f,1,30)<0&&errno!=EINTR)return 0;
            continue;
        }
        return 0;
    }
    return 1;
}
static int ws_read_frame(WsPeer *c,unsigned char *in,size_t *n){
    if(*n<2)return 0;
    unsigned op=in[0]&15,size=in[1]&127;
    if((in[0]&0x70)||!(in[1]&0x80))return -1002;
    if(!(in[0]&0x80)||op==2||!op)return -1003;
    if(op!=1&&op!=8&&op!=9&&op!=10)return -1002;
    if(op>=8&&size>125)return -1002;
    size_t h=2;
    if(size==127)return -1009;
    if(size==126){
        if(*n<4)return 0;
        size=((unsigned)in[2]<<8)|in[3];h=4;
        if(size<126)return -1002;
    }
    if(size>WS_PAYLOAD)return -1009;
    if(*n<h+4+size)return 0;
    unsigned char *data=in+h+4;
    for(unsigned i=0;i<size;i++)data[i]^=in[h+(i&3)];
    if(op==8){
        if(size==1)return -1002;
        int code=size?((int)data[0]<<8)|data[1]:1000;
        if(code<1000||code>=5000||(code>=1004&&code<=1006)||(code>=1015&&code<3000))return -1002;
        if(size>=2&&!ws_utf8(data+2,size-2))return -1007;
        return -code;
    }
    if(op==1&&!ws_utf8(data,size))return -1007;
    ws_deliver(c,op,data,size);
    size_t consumed=h+4+size;
    memmove(in,in+consumed,*n-consumed);*n-=consumed;
    return 1;
}
static void *ws_peer(void *arg){
    WsPeer *c=arg;
    const int fd=c->fd;
    unsigned char in[WS_PAYLOAD+8],out[WS_PAYLOAD+4];
    char header[256];
    size_t n=0;
    int len=snprintf(header,sizeof header,
        "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
        "Sec-WebSocket-Accept: %s\r\nSec-WebSocket-Protocol: plain.live\r\n\r\n",c->accept);
    if(len<=0||(size_t)len>=sizeof header||!ws_write(fd,(unsigned char*)header,(size_t)len,monotonic_seconds()+1))goto end;
    double burst_at=monotonic_seconds(),last=burst_at,partial=last;
    int burst=0;
    for(;;){
        WsMessage next;
        int queued=0,code;
        double now=monotonic_seconds();
        pthread_mutex_lock(&ws_mu);
        code=c->closing;
        if(!code&&c->size){next=c->queue[c->head];c->head=(c->head+1)%WS_QUEUE;c->size--;queued=1;}
        pthread_mutex_unlock(&ws_mu);
        if(!code&&((n&&now-partial>=5)||now-last>=120))code=1008;
        if(code){
            unsigned char close_msg[2]={(unsigned char)(code>>8),(unsigned char)code};
            size_t made=ws_frame(out,8,close_msg,2);
            (void)ws_write(fd,out,made,now+0.2);break;
        }
        if(queued){
            size_t made=ws_frame(out,next.op,next.data,next.n);
            if(!ws_write(fd,out,made,now+1))break;
        }
        struct pollfd watch={fd,POLLIN,0};
        int rc=poll(&watch,1,queued?0:25);
        if(rc<0){if(errno==EINTR)continue;break;}
        if(!rc)continue;
        if(!(watch.revents&POLLIN)||n==sizeof in)break;
        ssize_t got=recv(fd,in+n,sizeof in-n,0);
        if(got<0&&(errno==EAGAIN||errno==EWOULDBLOCK||errno==EINTR))continue;
        if(got<=0)break;
        last=monotonic_seconds();
        if(!n)partial=last;
        n+=(size_t)got;
        int parsed;
        while((parsed=ws_read_frame(c,in,&n))>0){
            if(last-burst_at>=1){burst=0;burst_at=last;}
            if(++burst>=64){parsed=-1008;break;}
        }
        if(parsed<0){pthread_mutex_lock(&ws_mu);ws_cut(c,-parsed);pthread_mutex_unlock(&ws_mu);}
    }
end:
    close_connection(fd,NULL);
    pthread_mutex_lock(&ws_mu);
    *c=(WsPeer){0};
    pthread_cond_broadcast(&ws_empty);
    pthread_mutex_unlock(&ws_mu);
    return NULL;
}
static void ws_shutdown(void){
    pthread_mutex_lock(&ws_mu);
    ws_stopping=1;
    for(;;){
        int live=0;
        for(int i=0;i<WS_CLIENTS;i++)if(ws_peers[i].used){ws_cut(&ws_peers[i],1001);live++;}
        if(!live)break;
        pthread_cond_wait(&ws_empty,&ws_mu);
    }
    pthread_mutex_unlock(&ws_mu);
}
static char *ws_error(int code,const char *body){
    status=code;forced_type=api_json_type;buf_puts(&page,body);return pl_strdup("");
}
static char *ws_open(const char *room,int account){
#ifdef PL_WS_OIDC_CONFIGURED
    if(PL_WS_OIDC_CONFIGURED())return ws_error(403,"{\"error\":\"Forbidden\"}");
#endif
    const char *host=pl_request_header("Host"), *origin=pl_request_header("Origin");
    const char *key=pl_request_header("Sec-WebSocket-Key"), *protocol=pl_request_header("Sec-WebSocket-Protocol");
    char expected[64],offer[96];
    size_t hn=strlen(host),rn=strlen(room);
    const char *colon=strchr(host,':');
    size_t addr=colon?(size_t)(colon-host):hn;
    int local=(addr==9&&!memcmp(host,"localhost",9))||(addr==9&&!memcmp(host,"127.0.0.1",9));
    if(!local||hn>40||rq->ssl||(ntohl(rq->address)>>24)!=127||rn>=WS_ROOM||cookie)
        return ws_error(403,"{\"error\":\"Forbidden\"}");
    if(colon&&(strspn(colon+1,"0123456789")!=strlen(colon+1)||!colon[1]))
        return ws_error(403,"{\"error\":\"Forbidden\"}");
    snprintf(expected,sizeof expected,"http://%s",host);
    if(strcmp(origin,expected))return ws_error(403,"{\"error\":\"Forbidden\"}");
    snprintf(offer,sizeof offer,"plain.live, plain.csrf.%s",rq->token);
    if(!pl_secret_eq(protocol,offer))return ws_error(403,"{\"error\":\"Forbidden\"}");
    if(rq->raw_len||req.n!=(size_t)(rq->headers_end-req.p+4)||
       !ws_token(pl_request_header("Connection"),"upgrade")||
       strcasecmp(pl_request_header("Upgrade"),"websocket")||
       strcmp(pl_request_header("Sec-WebSocket-Version"),"13")||!ws_key(key))
        return ws_error(400,"{\"error\":\"Invalid WebSocket upgrade\"}");
    pthread_mutex_lock(&ws_mu);
    WsPeer *slot=NULL;
    if(!ws_stopping)for(int i=0;i<WS_CLIENTS;i++)if(!ws_peers[i].used){slot=&ws_peers[i];break;}
    if(!slot){pthread_mutex_unlock(&ws_mu);return ws_error(503,"{\"error\":\"WebSocket capacity full\"}");}
    int flags=fcntl(client,F_GETFL);
    if(flags<0||fcntl(client,F_SETFL,flags|O_NONBLOCK)<0){
        pthread_mutex_unlock(&ws_mu);return ws_error(503,"{\"error\":\"WebSocket unavailable\"}");
    }
    *slot=(WsPeer){.used=1,.fd=client,.visitor=rq->visitor,.account=account};
    memcpy(slot->room,room,rn+1);ws_accept_key(slot->accept,key);
    pthread_t t;
    if(pthread_create(&t,NULL,ws_peer,slot)){
        *slot=(WsPeer){0};(void)fcntl(client,F_SETFL,flags);
        pthread_mutex_unlock(&ws_mu);return ws_error(503,"{\"error\":\"WebSocket unavailable\"}");
    }
    pthread_detach(t);
    client=-1;handled=1;status=101;
    pthread_mutex_unlock(&ws_mu);
    return pl_strdup("");
}
