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
static char *owned_form_value(char **proof) {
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
        else if(proof&&!strcmp(key,"proof")&&!*proof)*proof=url_decode(eq+1,(size_t)(next-eq-1),1);
        else return NULL;
        p=next==end?end:next+1;
    }
    if (!token||!value||(proof&&!*proof)) return NULL;
    RestScan bytes={(const unsigned char *)value,(const unsigned char *)value+strlen(value)};
    while(bytes.p<bytes.end){
        unsigned ch=*bytes.p++;
        if(ch>=128&&!rest_utf8(&bytes,ch)) return NULL;
    }
    return value;
}
extern char *pl_workspace_status(const char *,const char *,const char *,const char *,
                                 const char *,const char *,const char *,const char *) __attribute__((weak));
typedef struct { const char *file,*ns; Map *reads; } OwnedDurable;
static OwnedDurable owned_durable(void){
    const char *file=getenv("PLAIN_WORKSPACE_DATABASE"),*ns=getenv("PLAIN_WORKSPACE_NAMESPACE");
    return (OwnedDurable){file&&*file?file:NULL,ns,NULL};
}
static void owned_database_error(void){
    page.n=0;
    if(page.p)page.p[0]=0;
    rest_reply(503,"{\"error\":\"Workspace database unavailable\"}");
}
static int64_t *owned_live(OwnedDurable *d,const char *api,const char *space,const char *email,
                            const Kind *kind,int64_t *row,unsigned ks,unsigned es,const char *value){
    if(!d||!d->file)return row;
    if(d->file[0]!='/'||!d->ns||!owned_id(d->ns)||!pl_workspace_status)return NULL;
    const char *got=NULL;
    if(!value){
        if(!d->reads)d->reads=pl_map_new(1);
        if(pl_map_has(d->reads,row[ks]))
            got=(const char *)(intptr_t)pl_map_get_or_new(d->reads,row[ks],"s");
    }
    if(!got)got=pl_workspace_status(d->file,d->ns,api,space,email,owned_text(row,ks),owned_text(row,es),value);
    if(!got)return NULL;
    if(!value)pl_map_set(d->reads,row[ks],(int64_t)(intptr_t)got);
    size_t bytes=((size_t)kind->nfields+1)*sizeof(*row);
    int64_t *copy=GC_MALLOC(bytes);
    memcpy(copy,row,bytes);
    copy[es]=(int64_t)(intptr_t)got;
    return copy;
}
static List *owned_access(List *rows,const char *api,const char *key,const char *owner,const char *edit,
                  const char *email,const char *required,const char *role,const char *desc,
                  const char *space_field,const char *space,int may_edit,const char *form_token,OwnedDurable *durable) {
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
    unsigned ss=space_field?owned_field(kind,space_field):0;
    if(!ks||!os||!es||(space_field&&!ss)||count>(durable&&durable->file?64:4096)){
        rest_reply(500,"{\"error\":\"Invalid record collection\"}");return rows;
    }
    Map *index=pl_map_new(1);
    for(int64_t i=0;i<count;i++){
        int64_t *row=(int64_t *)(intptr_t)rows->items[i];
        if(row&&ss&&strcmp(owned_text(row,ss),space))continue;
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
                if((ss&&strcmp(owned_text(row,ss),space))||strcmp(owned_text(row,os),email))continue;
                if(!first)buf_puts(&result,", ");
                row=owned_live(durable,api,space,email,kind,row,ks,es,NULL);
                if(!row){owned_database_error();return rows;}
                first=0;pl_json_write(&result,(int64_t)(intptr_t)row,desc+1);
            }
            buf_putc(&result,']');rest_reply(200,result.p);
        }else{
            buf_puts(&page,"<h1>Your records</h1><ul>");
            for(int64_t i=0;i<count;i++){
                int64_t *row=(int64_t *)(intptr_t)rows->items[i];
                if((ss&&strcmp(owned_text(row,ss),space))||strcmp(owned_text(row,os),email))continue;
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
        row=owned_live(durable,api,space,email,kind,row,ks,es,NULL);
        if(!row){owned_database_error();return rows;}
        value=(int64_t)(intptr_t)row;
        if(json) rest_reply(200,owned_json(value,desc+1));
        else{
            buf_puts(&page,"<h1>");put_html(&page,id);buf_puts(&page,"</h1><dl>");
            for(int i=0;i<kind->nfields;i++){
                buf_puts(&page,"<dt>");put_html(&page,kind->fields[i]);buf_puts(&page,"</dt><dd>");
                put_html(&page,owned_text(row,(unsigned)i+1));buf_puts(&page,"</dd>");
            }
            buf_puts(&page,"</dl>");
            if(!may_edit)return rows;
            buf_puts(&page,"<form method=\"post\" action=\"");buf_puts(&page,base);buf_putc(&page,'/');
            put_html(&page,id);buf_puts(&page,"\"><input type=\"hidden\" name=\"_csrf\" value=\"");
            put_html(&page,form_token);buf_puts(&page,"\"><label>");put_html(&page,edit);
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
    if(!*token||!pl_secret_eq(token,json?rq->token:form_token)){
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
    }else new_text=owned_form_value(NULL);
    if(!new_text||strlen(new_text)>4096){owned_bad();return rows;}
    if(durable&&durable->file){
        row=owned_live(durable,api,space,email,kind,row,ks,es,new_text);
        if(!row){owned_database_error();return rows;}
        value=(int64_t)(intptr_t)row;
    }else row[es]=(int64_t)(intptr_t)new_text;
    if(json)rest_reply(200,owned_json(value,desc+1));
    else{
        Buf target={0};buf_puts(&target,base);buf_putc(&target,'/');buf_puts(&target,id);
        pl_redirect(target.p);
    }
    return rows;
}

List *pl_owned_acl(List *rows,const char *api,const char *key,const char *owner,const char *edit,
                  const char *email,const char *required,const char *role,const char *desc) {
    return owned_access(rows,api,key,owner,edit,email,required,role,desc,NULL,NULL,1,rq->token,NULL);
}

/* Authored grants were validated by the frontend. Active selection is tied to the
   current visitor cookie via its CSRF token; new sign-in/out invalidates it. */
static char *owned_slice(const char *p,size_t n) {
    char *result=GC_MALLOC_ATOMIC(n+1);
    memcpy(result,p,n);result[n]=0;return result;
}
static int owned_version(List *rows,const char *desc,const char *field,const char *current,
                         const char *owner,const char *email,const char *epoch,char version[65],OwnedDurable *durable,
                         const char *api,const char *key,const char *edit) {
    const Kind *kind=pl_kind(desc+1);
    unsigned ss=owned_field(kind,field),os=owned_field(kind,owner);
    unsigned ks=owned_field(kind,key),es=owned_field(kind,edit);
    if(!ss||!os||!ks||!es||pl_list_len(rows)>(durable&&durable->file?64:4096))return 0;
    Buf snapshot={0};
    for(int64_t i=0;i<pl_list_len(rows);i++){
        int64_t *r=(int64_t *)(intptr_t)rows->items[i];
        if(r&&!strcmp(owned_text(r,ss),current)&&!strcmp(owned_text(r,os),email)){
            r=owned_live(durable,api,current,email,kind,r,ks,es,NULL);
            if(!r)return 0;
            pl_json_write(&snapshot,(int64_t)(intptr_t)r,desc+1);
            buf_putc(&snapshot,'\n');
        }
    }
    pl_hmac_sha256_hex(epoch,32,nz(snapshot.p),snapshot.n,version);
    return 1;
}
List *pl_workspace_acl(List *rows,const char *api,const char *key,const char *owner,const char *edit,
                      const char *email,const char *required,const char *role,const char *field,
                      const char *grants,const char **active,const char *desc) {
    (void)role;
    const char *names[128],*roles[128],*credentials[128];
    const char *all_credentials[128];
    unsigned n=0, total=0;
    for(const char *p=grants;*p;){
        const char *end=strchr(p,';'); if(!end)end=p+strlen(p);
        const char *comma=memchr(p,',',(size_t)(end-p));
        if(!comma)break;
        const char *second=memchr(comma+1,',',(size_t)(end-comma-1));
        if(!second)break;
        const char *third=memchr(second+1,',',(size_t)(end-second-1));
        if(!third)break;
        if(total==128)break;
        const char *credential=owned_slice(third+1,(size_t)(end-third-1));
        all_credentials[total++]=credential;
        if((size_t)(comma-p)==strlen(email)&&!memcmp(email,p,(size_t)(comma-p))){
            names[n]=owned_slice(comma+1,(size_t)(second-comma-1));
            roles[n]=owned_slice(second+1,(size_t)(third-second-1));
            credentials[n++]=credential;
        }
        p=*end?end+1:end;
    }
    if(!*email){
        rest_reply(403,"{\"error\":\"Forbidden\"}");return rows;
    }
    const char *state=nz(*active),*sep=strchr(state,':'),*bound=sep?strchr(sep+1,':'):NULL;
    const char *epoch="",*current="",*current_role="";
    if(bound&&bound-sep==65&&!memcmp(rq->token,sep+1,64)&&strlen(bound+1)==32)
        for(unsigned i=0;i<n;i++)
            if(strlen(names[i])==(size_t)(sep-state)&&!memcmp(names[i],state,(size_t)(sep-state))){
                current=names[i];current_role=roles[i];epoch=bound+1;break;
            }
    if(!strcmp(path,"/workspace")||!strcmp(path,"/workspace/")){
        int browser=!strncmp(pl_request_header("Accept"),"text/html",9);
        if(!strcmp(method,"POST")){
            const char *media=pl_request_header("Content-Type");
            static const char form[]="application/x-www-form-urlencoded";
            if(strncasecmp(media,form,sizeof(form)-1)||(media[sizeof(form)-1]&&media[sizeof(form)-1]!=';')){
                rest_reply(415,"{\"error\":\"Expected form data\"}");return rows;
            }
            char *proof=NULL;
            const char *name=owned_form_value(&proof);
            if(!name){
                rest_reply(400,"{\"error\":\"Expected a workspace form\"}");return rows;
            }
            unsigned i=0;while(i<n&&strcmp(name,names[i]))i++;
            const char *secret=i<n?nz(getenv(credentials[i])):"";
            size_t length=strlen(secret);
            if(i==n||!pl_secret_eq(rq->submitted_token,rq->token)||length<32||length>128||
               strspn(secret,"abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")!=length||
               !pl_secret_eq(secret,proof)){
                rest_reply(403,"{\"error\":\"Forbidden\"}");return rows;
            }
            unsigned matches=0;
            for(unsigned j=0;j<total;j++)
                matches+=(unsigned)pl_secret_eq(secret,nz(getenv(all_credentials[j])));
            if(matches!=1){rest_reply(403,"{\"error\":\"Forbidden\"}");return rows;}
            unsigned char bytes[16];char hex[33];
            pl_random_bytes(bytes,sizeof bytes);
            for(unsigned j=0;j<16;j++)snprintf(hex+2*j,3,"%02x",bytes[j]);
            Buf next={0};buf_puts(&next,names[i]);buf_putc(&next,':');buf_puts(&next,rq->token);
            buf_putc(&next,':');buf_puts(&next,hex);
            *active=buf_take(&next);current=names[i];current_role=roles[i];
            epoch=strrchr(*active,':')+1;
            if(browser){
                Buf target={0};buf_puts(&target,"/owned");buf_puts(&target,api+4);
                pl_redirect(target.p);return rows;
            }
        }else if(strcmp(method,"GET")){
            rq->allow="GET, POST";rest_reply(405,"{\"error\":\"Method not allowed\"}");return rows;
        }
        if(browser){
            buf_puts(&page,"<h1>Workspaces</h1>");
            if(*current){buf_puts(&page,"<p>Active workspace: ");buf_puts(&page,current);buf_puts(&page,"</p>");}
            buf_puts(&page,"<form method=\"post\" action=\"/workspace\"><input type=\"hidden\" name=\"_csrf\" value=\"");
            buf_puts(&page,rq->token);
            buf_puts(&page,"\"><label>Workspace <input name=\"value\"></label><label>Invitation <input name=\"proof\" type=\"password\"></label><button>Switch</button></form>");
        }else{
            Buf b={0};buf_puts(&b,"{\"active\":");buf_puts(&b,owned_json((int64_t)(intptr_t)current,"s"));
            buf_puts(&b,",\"epoch\":");buf_puts(&b,owned_json((int64_t)(intptr_t)epoch,"s"));
            buf_puts(&b,",\"role\":");buf_puts(&b,owned_json((int64_t)(intptr_t)current_role,"s"));
            buf_puts(&b,",\"workspaces\":[");
            if(*current)buf_puts(&b,owned_json((int64_t)(intptr_t)current,"s"));
            buf_puts(&b,"]}");rest_reply(200,b.p);
        }
        return rows;
    }
    if(!*current){rest_reply(403,"{\"error\":\"Select a workspace\"}");return rows;}
    OwnedDurable durable=owned_durable();
    static const char events[]="/workspace/events/";
    if(!strncmp(path,events,sizeof(events)-1)){
        if(strcmp(method,"GET")){
            rq->allow="GET";rest_reply(405,"{\"error\":\"Method not allowed\"}");return rows;
        }
        const char *event_epoch=path+sizeof(events)-1;
        size_t n=strlen(event_epoch);
        if(n==33&&event_epoch[32]=='/')n--;
        if(n!=32||memcmp(event_epoch,epoch,32)){
            rest_reply(409,"{\"error\":\"Workspace changed\"}");return rows;
        }
        char version[65];
        if(!owned_version(rows,desc,field,current,owner,email,epoch,version,&durable,api,key,edit)){
            if(durable.file)owned_database_error();
            else rest_reply(500,"{\"error\":\"Invalid record collection\"}");
            return rows;
        }
        buf_puts(&page,"retry: 1000\n");
        if(strcmp(pl_request_header("Last-Event-ID"),version)){
            buf_puts(&page,"id: ");buf_puts(&page,version);
            buf_puts(&page,"\nevent: workspace\ndata: changed\n");
        }
        buf_putc(&page,'\n');forced_type="text/event-stream";handled=1;
        return rows;
    }
    int may_edit=!strcmp(current_role,required);
    if((!strcmp(method,"POST")||!strcmp(method,"PATCH"))&&!may_edit){
        rest_reply(403,"{\"error\":\"Forbidden\"}");return rows;
    }
    if(!strcmp(method,"PATCH")&&!pl_secret_eq(pl_request_header("X-Plain-Workspace"),epoch)){
        rest_reply(409,"{\"error\":\"Workspace changed\"}");return rows;
    }
    char form_token[65];
    pl_hmac_sha256_hex(rq->token,64,epoch,32,form_token);
    List *result=owned_access(rows,api,key,owner,edit,email,"","",desc,field,current,may_edit,form_token,&durable);
    if(status==200&&!strcmp(method,"GET")&&!strncmp(path,"/owned/",7)){
        char version[65];
        if(owned_version(rows,desc,field,current,owner,email,epoch,version,&durable,api,key,edit)){
            buf_puts(&page,"<p>Active workspace: ");put_html(&page,current);
            buf_puts(&page,". <a href=\"/workspace\">Switch workspace</a></p><script nonce=\"");
            buf_puts(&page,rq->nonce);buf_puts(&page,"\" data-events=\"/workspace/events/");
            buf_puts(&page,epoch);buf_puts(&page,"\" data-version=\"");
            buf_puts(&page,version);buf_puts(&page,"\">");
            buf_puts(&page,"(()=>{const node=document.currentScript, stream=new EventSource(node.dataset.events); let closed=false; const close=()=>{closed=true;stream.close();}; addEventListener('pagehide',close,{once:true}); stream.addEventListener('workspace',event=>{if(!closed&&event.lastEventId!==node.dataset.version){close();location.reload();}});})();");
            buf_puts(&page,"</script>");
        }else if(durable.file)owned_database_error();
    }
    return result;
}
