/* Private JSON-object resource implementation, included only in web.c.
 * The bounded scanner retains exact input value bytes; no coercion or DB ABI. */
enum { REST_BYTES = 65536, REST_FIELDS = 128, REST_DEPTH = 32 };
typedef struct { const char *start,*end,*value; char *name; } RestField;
typedef struct { RestField entry[REST_FIELDS]; unsigned n; } RestFields;
typedef struct { const unsigned char *p,*end; } RestScan;

static void rest_ws(RestScan *s) {
    while (s->p<s->end && (*s->p==' ' || *s->p=='\t' || *s->p=='\r' || *s->p=='\n')) s->p++;
}
static int rest_take(RestScan *s,unsigned char ch) {
    if (s->p==s->end || *s->p!=ch) return 0;
    s->p++; return 1;
}
static int rest_hex(RestScan *s,unsigned *value) {
    if (s->end-s->p<4) return 0;
    *value=0;
    for (unsigned i=0;i<4;i++) {
        unsigned c=*s->p++, n=c>='0'&&c<='9'?c-'0':c>='a'&&c<='f'?c-'a'+10:c>='A'&&c<='F'?c-'A'+10:16;
        if(n>15)return 0;
        *value=(*value<<4)|n;
    }
    return 1;
}
static int rest_utf8(RestScan *s,unsigned c) {
    unsigned n, cp, minimum;
    if(c>=0xc2&&c<=0xdf){n=1;cp=c&31;minimum=0x80;}
    else if(c>=0xe0&&c<=0xef){n=2;cp=c&15;minimum=0x800;}
    else if(c>=0xf0&&c<=0xf4){n=3;cp=c&7;minimum=0x10000;}
    else return 0;
    if((size_t)(s->end-s->p)<n)return 0;
    while(n--){c=*s->p++;if((c&0xc0)!=0x80)return 0;cp=(cp<<6)|(c&63);}
    return cp>=minimum&&cp<=0x10ffff&&!(cp>=0xd800&&cp<=0xdfff);
}
static int rest_string(RestScan *s) {
    if(!rest_take(s,'"'))return 0;
    while(s->p<s->end){
        unsigned c=*s->p++;
        if(c=='"')return 1;
        if(c<0x20 || (c>=0x80&&!rest_utf8(s,c)))return 0;
        if(c!='\\')continue;
        if(s->p==s->end)return 0;
        c=*s->p++;
        if(c&&strchr("\"\\/bfnrt",c))continue;
        if(c!='u')return 0;
        unsigned cp,lo;
        if(!rest_hex(s,&cp)||!cp)return 0;
        if(cp>=0xd800&&cp<=0xdbff){
            if(!rest_take(s,'\\')||!rest_take(s,'u')||!rest_hex(s,&lo)||lo<0xdc00||lo>0xdfff)return 0;
        }else if(cp>=0xdc00&&cp<=0xdfff)return 0;
    }
    return 0;
}
static int rest_digits(RestScan *s){
    const unsigned char *p=s->p;
    while(s->p<s->end&&*s->p>='0'&&*s->p<='9')s->p++;
    return s->p!=p;
}
static int rest_value(RestScan *s,unsigned depth,RestFields *top) {
    if(depth>REST_DEPTH)return 0;
    rest_ws(s);
    if(s->p==s->end)return 0;
    unsigned kind=*s->p;
    if(kind=='{'||kind=='['){
        unsigned close=kind=='{'?'}':']';
        s->p++;rest_ws(s);
        if(rest_take(s,close))return 1;
        for(;;){
            const unsigned char *start=s->p;
            char *name=NULL;
            if(kind=='{'){
                if(!rest_string(s))return 0;
                if(top){
                    if(top->n==REST_FIELDS)return 0;
                    size_t n=(size_t)(s->p-start);
                    char *key=pl_alloc_text(n+1);memcpy(key,start,n);key[n]=0;
                    J *j=jparse(key);if(!j||j->type!=J_STR){jfree(j);return 0;}
                    name=pl_strdup(j->s);jfree(j);
                    for(unsigned i=0;i<top->n;i++)if(!strcmp(name,top->entry[i].name))return 0;
                }
                rest_ws(s);if(!rest_take(s,':'))return 0;
            }
            rest_ws(s);
            const unsigned char *value=s->p;
            if(!rest_value(s,depth+1,NULL))return 0;
            if(top)top->entry[top->n++]=(RestField){(const char *)start,(const char *)s->p,(const char *)value,name};
            rest_ws(s);
            if(rest_take(s,close))return 1;
            if(!rest_take(s,','))return 0;
            rest_ws(s);
        }
    }
    if(kind=='"')return rest_string(s);
    const char *word=kind=='t'?"true":kind=='f'?"false":kind=='n'?"null":NULL;
    if(word){
        size_t n=strlen(word);
        if((size_t)(s->end-s->p)<n||memcmp(s->p,word,n))return 0;
        s->p+=n;return 1;
    }
    (void)rest_take(s,'-');
    if(!rest_take(s,'0')&&!rest_digits(s))return 0;
    if(rest_take(s,'.')&&!rest_digits(s))return 0;
    if(rest_take(s,'e')||rest_take(s,'E')){
        if(!rest_take(s,'+'))(void)rest_take(s,'-');
        if(!rest_digits(s))return 0;
    }
    return 1;
}
static int rest_object(const char *data,size_t len,RestFields *fields){
    if(len>REST_BYTES)return 0;
    RestScan s={(const unsigned char *)data,(const unsigned char *)data+len};
    rest_ws(&s);
    if(s.p==s.end||*s.p!='{'||!rest_value(&s,0,fields))return 0;
    rest_ws(&s);return s.p==s.end;
}
static void rest_member(Buf *out,RestField f,unsigned *count){
    if((*count)++)buf_putc(out,',');
    buf_put(out,f.start,(size_t)(f.end-f.start));
}
static char *rest_patch(const char *current,const RestFields *changes){
    RestFields old={0};
    if(!rest_object(current,strlen(current),&old))return NULL;
    Buf out={0};unsigned count=0;buf_putc(&out,'{');
    for(unsigned i=0;i<old.n;i++){
        unsigned j=0;
        while(j<changes->n&&strcmp(old.entry[i].name,changes->entry[j].name))j++;
        if(j==changes->n)rest_member(&out,old.entry[i],&count);
    }
    for(unsigned j=0;j<changes->n;j++)rest_member(&out,changes->entry[j],&count);
    buf_putc(&out,'}');
    return count<=REST_FIELDS&&out.n<=REST_BYTES?buf_take(&out):NULL;
}
static void rest_reply(int code,const char *data){
    status=code;forced_type=api_json_type;
    if(data)buf_puts(&page,data);
}
static int rest_json_type(void){
    const char *type=pl_request_header("Content-Type");
    size_t n=strcspn(type,";");
    while(n&&(type[n-1]==' '||type[n-1]=='\t'))n--;
    return n==16&&!strncasecmp(type,"application/json",16);
}
/* The returned value is only assigned by a write rule, under the existing
 * visitor stripe lock. No mutation occurs on any rejected request. */
static char *rest_resource(char *current,const char *address){
    current=(char*)nz(current);
    if(!strcmp(method,"GET")){
        rest_reply(*current?200:404,*current?current:"{\"error\":\"Not found\"}");
        return current;
    }
    int post=!strcmp(method,"POST"), put=!strcmp(method,"PUT");
    int patch=!strcmp(method,"PATCH"), del=!strcmp(method,"DELETE");
    if(!(post||put||patch||del)){
        rq->allow="GET, POST, PUT, PATCH, DELETE";
        rest_reply(405,"{\"error\":\"Method not allowed\"}");return current;
    }
    const char *token=pl_request_header("X-Plain-CSRF");
    if(!*token||!pl_secret_eq(token,rq->token)){
        rest_reply(403,"{\"error\":\"Forbidden\"}");return current;
    }
    if(post&&*current){rest_reply(409,"{\"error\":\"Already exists\"}");return current;}
    if(!post&&!*current){rest_reply(404,"{\"error\":\"Not found\"}");return current;}
    if(del){rest_reply(204,NULL);return pl_strdup("");}
    if(!rest_json_type()){rest_reply(415,"{\"error\":\"Expected application/json\"}");return current;}
    if(rq->raw_len>REST_BYTES){rest_reply(413,"{\"error\":\"JSON object too large\"}");return current;}
    RestFields fields={0};
    if(!rest_object(rq->raw_body,rq->raw_len,&fields)){
        rest_reply(400,"{\"error\":\"Expected a valid JSON object\"}");return current;
    }
    char *value=patch?rest_patch(current,&fields):pl_request_body();
    if(!value){rest_reply(413,"{\"error\":\"JSON object too large\"}");return current;}
    if(post)location=pl_strdup(address);
    rest_reply(post?201:200,value);
    return value;
}
