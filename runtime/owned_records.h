/* Privileged generated record routes only; included after the strict REST parser. */
static int owned_id(const char *s) {
    size_t n = strlen(s);
    return n && n <= 64 && strspn(s, "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-") == n;
}
static unsigned owned_field(const Kind *kind,const char *name) {
    for (int i=0;i<kind->nfields;i++)
        if (!strcmp(kind->fields[i],name) && !strcmp(kind->descs[i],"s")) return (unsigned)i+1;
    return 0;
}
static const char *owned_text(int64_t *r,unsigned slot) { return nz((const char *)(intptr_t)r[slot]); }
static char *owned_json(int64_t v,const char *desc) { Buf b={0}; pl_json_write(&b,v,desc);return buf_take(&b); }
static void owned_bad(void) {
    rest_reply(400,"{\"error\":\"Only the editable text field may be written\"}");
}
static char *owned_form_value(void) {
    const char *p=rq->raw_body,*end=p+rq->raw_len;
    for (const char *b=p;b<end;b++)
        if (!*b||(end-b>=3&&b[0]=='%'&&b[1]=='0'&&b[2]=='0')) return NULL;
    char *value=NULL; int token=0;
    while (p<end) {
        const char *next=memchr(p,'&',(size_t)(end-p));
        if(!next)next=end;
        const char *eq=memchr(p,'=',(size_t)(next-p));
        if(!eq)return NULL;
        char *key=url_decode(p,(size_t)(eq-p),1);
        if(!strcmp(key,"value")&&!value)value=url_decode(eq+1,(size_t)(next-eq-1),1);
        else if(!strcmp(key,"_csrf")&&!token)token=1;
        else return NULL;
        p=next==end?end:next+1;
    }
    if (!token||!value) return NULL;
    RestScan bytes={(const unsigned char *)value,(const unsigned char *)value+strlen(value)};
    while(bytes.p<bytes.end){
        unsigned ch=*bytes.p++;
        if(ch>=128&&!rest_utf8(&bytes,ch)) return NULL;
    }
    return value;
}
List *pl_owned_acl(List *rows,const char *api,const char *key,const char *owner,const char *edit,
                  const char *email,const char *required,const char *role,const char *desc) {
    if(!*email||(*required&&strcmp(required,role))){
        rest_reply(403,"{\"error\":\"Forbidden\"}");return rows;
    }
    Buf ui={0};buf_puts(&ui,"/owned");buf_puts(&ui,api+4);
    size_t api_n=strlen(api);
    int json=!strncmp(path,api,api_n)&&(!path[api_n]||path[api_n]=='/');
    const char *base=json?api:ui.p;
    size_t n=strlen(base);
    if(strncmp(path,base,n)||(path[n]&&path[n]!='/')){
        rest_reply(404,"{\"error\":\"Not found\"}");return rows;
    }
    const char *id=path[n]?path+n+1:"";
    size_t id_n=strlen(id);
    char may_id[65];
    if(id_n&&id[id_n-1]=='/'&&id_n<=65){memcpy(may_id,id,id_n-1);may_id[id_n-1]=0;id=may_id;}
    int listing=!*id;
    int64_t count=pl_list_len(rows);
    const Kind *kind=pl_kind(desc+1);
    unsigned ks=owned_field(kind,key), os=owned_field(kind,owner), es=owned_field(kind,edit);
    if(!ks||!os||!es||count>4096){
        rest_reply(500,"{\"error\":\"Invalid record collection\"}");return rows;
    }
    Map *index=pl_map_new(1);
    for(int64_t i=0;i<count;i++){
        int64_t *row=(int64_t *)(intptr_t)rows->items[i];
        if(!row||pl_kind_at((int32_t)row[0])!=kind||!owned_id(owned_text(row,ks))||
           pl_map_has(index,row[ks])){
            rest_reply(500,"{\"error\":\"Invalid record collection\"}");return rows;
        }
        pl_map_set(index,row[ks],rows->items[i]);
    }
    if(listing&&!strcmp(method,"GET")){
        if(json){
            Buf result={0};int first=1;buf_putc(&result,'[');
            for(int64_t i=0;i<count;i++){
                int64_t *row=(int64_t *)(intptr_t)rows->items[i];
                if(strcmp(owned_text(row,os),email))continue;
                if(!first)buf_puts(&result,", ");
                first=0;pl_json_write(&result,rows->items[i],desc+1);
            }
            buf_putc(&result,']');rest_reply(200,result.p);
        }else{
            buf_puts(&page,"<h1>Your records</h1><ul>");
            for(int64_t i=0;i<count;i++){
                int64_t *row=(int64_t *)(intptr_t)rows->items[i];
                if(strcmp(owned_text(row,os),email))continue;
                buf_puts(&page,"<li><a href=\"");buf_puts(&page,base);buf_putc(&page,'/');
                put_html(&page,owned_text(row,ks));buf_puts(&page,"\">");
                put_html(&page,owned_text(row,ks));buf_puts(&page,"</a></li>");
            }
            buf_puts(&page,"</ul>");
        }
        return rows;
    }
    int64_t row_id=(int64_t)(intptr_t)id;
    if(listing){
        rq->allow="GET";rest_reply(405,"{\"error\":\"Method not allowed\"}");return rows;
    }
    if(!owned_id(id)||!pl_map_has(index,row_id)){
        rest_reply(404,"{\"error\":\"Not found\"}");return rows;
    }
    int64_t value=pl_map_get_or_new(index,row_id,desc+1);
    int64_t *row=(int64_t *)(intptr_t)value;
    if(strcmp(owned_text(row,os),email)){
        rest_reply(404,"{\"error\":\"Not found\"}");return rows;
    }
    if(!strcmp(method,"GET")){
        if(json) rest_reply(200,owned_json(value,desc+1));
        else{
            buf_puts(&page,"<h1>");put_html(&page,id);buf_puts(&page,"</h1><dl>");
            for(int i=0;i<kind->nfields;i++){
                buf_puts(&page,"<dt>");put_html(&page,kind->fields[i]);buf_puts(&page,"</dt><dd>");
                put_html(&page,owned_text(row,(unsigned)i+1));buf_puts(&page,"</dd>");
            }
            buf_puts(&page,"</dl><form method=\"post\" action=\"");buf_puts(&page,base);buf_putc(&page,'/');
            put_html(&page,id);buf_puts(&page,"\"><input type=\"hidden\" name=\"_csrf\" value=\"");
            put_html(&page,rq->token);buf_puts(&page,"\"><label>");put_html(&page,edit);
            buf_puts(&page," <input name=\"value\" value=\"");put_html(&page,owned_text(row,es));
            buf_puts(&page,"\"></label><button>Save</button></form>");
        }
        return rows;
    }
    if(strcmp(method,json?"PATCH":"POST")){
        rq->allow=json?"GET, PATCH":"GET, POST";
        rest_reply(405,"{\"error\":\"Method not allowed\"}");return rows;
    }
    const char *token=json?pl_request_header("X-Plain-CSRF"):rq->submitted_token;
    if(!*token||!pl_secret_eq(token,rq->token)){
        rest_reply(403,"{\"error\":\"Forbidden\"}");return rows;
    }
    char *new_text=NULL;
    if(json){
        if(!rest_json_type()){rest_reply(415,"{\"error\":\"Expected application/json\"}");return rows;}
        if(rq->raw_len>REST_BYTES){rest_reply(413,"{\"error\":\"JSON object too large\"}");return rows;}
        RestFields changes={0};
        if(!rest_object(rq->raw_body,rq->raw_len,&changes)||changes.n!=1||strcmp(changes.entry[0].name,edit)){
            owned_bad();return rows;
        }
        J *obj=jparse(pl_request_body()), *field=jget(obj,edit);
        if(field&&field->type==J_STR)new_text=pl_strdup(field->s);
        jfree(obj);
    }else new_text=owned_form_value();
    if(!new_text||strlen(new_text)>4096){owned_bad();return rows;}
    row[es]=(int64_t)(intptr_t)new_text;
    if(json)rest_reply(200,owned_json(value,desc+1));
    else{
        Buf target={0};buf_puts(&target,base);buf_putc(&target,'/');buf_puts(&target,id);
        pl_redirect(target.p);
    }
    return rows;
}
