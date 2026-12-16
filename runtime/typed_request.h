/* Private validated POST contract, emitted by the app frontends.
 * Sources remain separate; ordinary rules still get the old merged form. */
typedef struct {
    const char *where,*name,*type,*value;
    size_t len;
} TypedField;

static char *typed_bad(const char *where,const char *name) {
    rest_reply(400,NULL);
    buf_puts(&page,"{\"error\":\"Invalid request field\",\"in\":");
    json_text(&page,where);
    buf_puts(&page,",\"field\":");
    json_text(&page,name);
    buf_putc(&page,'}');
    return "";
}
static char *typed_decode(const char *s,size_t n,int plus) {
    char *text=pl_alloc_text(n+1);
    size_t used=0;
    for(size_t i=0;i<n;i++){
        unsigned char c=s[i];
        if(c>=128)return NULL;
        if(c=='%'){
            if(n-i<3)return NULL;
            int a=hex(s[i+1]), b=hex(s[i+2]);
            if(a<0||b<0)return NULL;
            c=(unsigned char)(a*16+b);i+=2;
        }else if(c=='+'&&plus)c=' ';
        if(!c)return NULL;
        text[used++]=(char)c;
    }
    text[used]=0;
    RestScan scan={(const unsigned char *)text,(const unsigned char *)text+used};
    while(scan.p<scan.end){ unsigned c=*scan.p++;if(c>=128&&!rest_utf8(&scan,c))return NULL; }
    return text;
}
static TypedField *typed_field(TypedField *f,int n,const char *where,const char *name,size_t len){
    for(int i=0;i<n;i++)
        if(!strcmp(f[i].where,where)&&strlen(f[i].name)==len&&!memcmp(f[i].name,name,len))return &f[i];
    return NULL;
}
static int typed_fits(const TypedField *f){
    if(!f->value)return 0;
    const char *p=f->value;
    size_t n=f->len;
    if(!strcmp(f->type,"string"))return strcmp(f->where,"body")||(n&&p[0]=='"');
    if(!strcmp(f->type,"boolean"))return (n==4&&!memcmp(p,"true",4))||(n==5&&!memcmp(p,"false",5));
    if(strcmp(f->type,"integer"))return 0;
    if(n&&*p=='-'){p++;n--;}
    if(!n||n>18||(n>1&&*p=='0'))return 0;
    for(size_t i=0;i<n;i++)if(p[i]<'0'||p[i]>'9')return 0;
    return 1;
}
static char *typed_values(J *contract,const char *pattern,const RestFields *object){
    TypedField fields[REST_FIELDS]={0};
    if(!contract||contract->type!=J_ARR||contract->len>REST_FIELDS)return typed_bad("body","");
    int n=contract->len;
    for(int i=0;i<n;i++){
        J *row=contract->items[i];
        if(row->type!=J_ARR||row->len!=3||row->items[0]->type!=J_STR||
           row->items[1]->type!=J_STR||row->items[2]->type!=J_STR)return typed_bad("body","");
        fields[i]=(TypedField){row->items[0]->s,row->items[1]->s,row->items[2]->s,NULL,0};
    }
    const char *p=pattern,*x=path;
    p+=strspn(p,"/");x+=strspn(x,"/");
    for(;;){
        size_t pn=strcspn(p,"/"),xn=strcspn(x,"/");
        if(pn>2&&p[0]=='{'&&p[pn-1]=='}'){
            TypedField *f=typed_field(fields,n,"path",p+1,pn-2);
            if(!f)return typed_bad("path","");
            f->value=typed_decode(x,xn,0);
            if(!f->value)return typed_bad("path",f->name);
            f->len=strlen(f->value);
        }
        if(!p[pn]||!x[xn])break;
        p+=pn+1;x+=xn+1;
    }
    for(p=rq->raw_query;*p;){
        size_t pn=strcspn(p,"&");
        const char *eq=memchr(p,'=',pn);
        if(pn){
            char *name=typed_decode(p,eq?(size_t)(eq-p):pn,1);
            if(!name)return typed_bad("query","");
            TypedField *f=typed_field(fields,n,"query",name,strlen(name));
            if(!f||!eq||f->value)return typed_bad("query",name);
            f->value=typed_decode(eq+1,(size_t)(p+pn-eq-1),1);
            if(!f->value)return typed_bad("query",name);
            f->len=strlen(f->value);
        }
        p+=pn+(p[pn]=='&');
    }
    for(unsigned i=0;i<object->n;i++){
        RestField entry=object->entry[i];
        TypedField *f=typed_field(fields,n,"body",entry.name,strlen(entry.name));
        if(!f)return typed_bad("body",entry.name);
        f->value=entry.value;f->len=(size_t)(entry.end-entry.value);
    }
    for(int i=0;i<n;i++)if(!typed_fits(&fields[i]))return typed_bad(fields[i].where,fields[i].name);
    nfields=0;keys=vals=NULL;
    for(int i=0;i<n;i++)if(strcmp(fields[i].where,"body"))add_field(fields[i].name,fields[i].value);
    return "ok";
}
static char *typed_check(const char *encoded,const char *pattern){
    const char *token=pl_request_header("X-Plain-CSRF");
    if(!*token||!pl_secret_eq(token,rq->token)){rest_reply(403,"{\"error\":\"Forbidden\"}");return "";}
    if(!rest_json_type()){rest_reply(415,"{\"error\":\"Expected application/json\"}");return "";}
    if(rq->raw_len>REST_BYTES){rest_reply(413,"{\"error\":\"JSON object too large\"}");return "";}
    RestFields data={0};
    if(!rest_object(rq->raw_body,rq->raw_len,&data)){
        rest_reply(400,"{\"error\":\"Expected a valid JSON object\"}");return "";
    }
    J *contract=jparse(encoded);
    char *result=typed_values(contract,pattern,&data);
    jfree(contract);
    return result;
}
