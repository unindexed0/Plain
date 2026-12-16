/* The protected workspace routes are the only callers. No requester supplies SQL or a filename. */
#define WS_TABLE "_plain_workspace_status_v1"
static const char ws_domain[]="plain-workspace-cache-v1";
extern char *pl_redis_workspace(int,const char *,const char *,const char *,const char *) __attribute__((weak));

static void ws_digest(const char *text,char out[65]){
    pl_hmac_sha256_hex(ws_domain,sizeof(ws_domain)-1,text,strlen(text),out);
}
static void ws_revision(char out[33]){
    unsigned char bytes[16];
    pl_random_bytes(bytes,sizeof bytes);
    for(unsigned j=0;j<16;j++)snprintf(out+2*j,3,"%02x",bytes[j]);
}
static sqlite3_stmt *ws_prepare(sqlite3 *db,const char *sql,const char *const *args,int nargs){
    sqlite3_stmt *st=NULL;
    if(sqlite3_prepare_v2(db,sql,-1,&st,NULL)!=SQLITE_OK){
        if(st)sqlite3_finalize(st);
        return NULL;
    }
    for(int i=0;i<nargs;i++)if(sqlite3_bind_text(st,i+1,args[i],-1,NULL)!=SQLITE_OK){
        sqlite3_finalize(st);return NULL;
    }
    return st;
}
static int ws_done(sqlite3 *db,const char *sql,const char *const *args,int n){
    sqlite3_stmt *st=ws_prepare(db,sql,args,n);
    if(!st)return 0;
    int ok=sqlite3_step(st)==SQLITE_DONE;
    sqlite3_finalize(st);return ok;
}
static int ws_hex(const char *s,unsigned size){
    return s&&strlen(s)==size&&strspn(s,"0123456789abcdef")==size;
}
static int ws_meta(sqlite3 *db,const char *scope,char revision[33],char digest[65]){
    sqlite3_stmt *st=ws_prepare(db,"SELECT revision,digest FROM " WS_TABLE " WHERE scope=?",&scope,1);
    if(!st)return 0;
    int ok=0;
    if(sqlite3_step(st)==SQLITE_ROW){
        const char *r=(const char *)sqlite3_column_text(st,0),*d=(const char *)sqlite3_column_text(st,1);
        if(ws_hex(r,32)&&ws_hex(d,64)){memcpy(revision,r,33);memcpy(digest,d,65);ok=1;}
    }
    sqlite3_finalize(st);return ok;
}
static char *ws_redis(int op,const char *key,const char *value){
    const char *endpoint=getenv("PLAIN_WORKSPACE_REDIS"),*password=getenv("PLAIN_WORKSPACE_REDIS_PASSWORD");
    return endpoint&&*endpoint&&pl_redis_workspace?pl_redis_workspace(op,endpoint,key,value,password?password:""):NULL;
}
char *pl_workspace_status(const char *file,const char *ns,const char *api,const char *space,
                          const char *owner,const char *id,const char *seed,const char *value){
    char scope[65],revision[33],digest[65],cache_key[128],candidate[65],fresh[33];
    size_t cap=strlen(ns)+strlen(api)+strlen(space)+strlen(owner)+strlen(id)+5;
    char *raw=malloc(cap);
    if(!raw)return NULL;
    snprintf(raw,cap,"%s\n%s\n%s\n%s\n%s",ns,api,space,owner,id);
    ws_digest(raw,scope);
    free(raw);
    pthread_once(&db_once,db_start);
    sqlite3 *db=NULL;
    const char *result=NULL;
    if(!have_sqlite||sqlite3_open_v2(file,&db,6,NULL)!=SQLITE_OK)goto end; /* READWRITE|CREATE */
    sqlite3_busy_timeout(db,150);
    int found=ws_meta(db,scope,revision,digest);
    if(value||!found){
        if(!ws_done(db,"BEGIN IMMEDIATE",NULL,0)||
            !ws_done(db,"CREATE TABLE IF NOT EXISTS " WS_TABLE " (scope TEXT PRIMARY KEY, revision TEXT NOT NULL,"
                       " digest TEXT NOT NULL, value TEXT NOT NULL) WITHOUT ROWID",NULL,0))goto end;
        found=ws_meta(db,scope,revision,digest);
        if(!found){
            ws_revision(revision);ws_digest(seed,digest);
            const char *args[]={scope,revision,digest,seed};
            if(!ws_done(db,"INSERT INTO " WS_TABLE " VALUES(?,?,?,?)",args,4))goto end;
        }
        if(value){
            ws_revision(fresh);ws_digest(value,candidate);
            const char *args[]={fresh,candidate,value,scope};
            if(!ws_done(db,"UPDATE " WS_TABLE " SET revision=?,digest=?,value=? WHERE scope=?",args,4))goto end;
            const char *check_args[]={scope,fresh,candidate,value};
            sqlite3_stmt *check=ws_prepare(db,"SELECT 1 FROM " WS_TABLE
                " WHERE scope=? AND revision=? AND digest=? AND value=?",check_args,4);
            if(!check)goto end;
            int persisted=sqlite3_step(check)==SQLITE_ROW;
            sqlite3_finalize(check);
            if(!persisted)goto end;
        }
        if(!ws_done(db,"COMMIT",NULL,0))goto end;
    }
    snprintf(cache_key,sizeof cache_key,"plain:workspace:v1:%s:%s",scope,revision);
    if(value){
        ws_redis(2,cache_key,""); /* best effort; old revision is already unreachable */
        result=value;goto end;
    }
    for(int retry=0; retry<3;retry++){
        snprintf(cache_key,sizeof cache_key,"plain:workspace:v1:%s:%s",scope,revision);
        char *cached=ws_redis(0,cache_key,"");
        if(cached){ws_digest(cached,candidate);if(!strcmp(candidate,digest)){result=cached;break;}}
        const char *args[]={scope,revision};
        sqlite3_stmt *st=ws_prepare(db,"SELECT value FROM " WS_TABLE " WHERE scope=? AND revision=?",args,2);
        if(!st)break;
        if(sqlite3_step(st)==SQLITE_ROW){
            const char *stored=(const char *)sqlite3_column_text(st,0);
            if(stored&&(size_t)sqlite3_column_bytes(st,0)==strlen(stored)){
                ws_digest(stored,candidate);
                if(!strcmp(candidate,digest))result=pl_strdup(stored);
            }
            sqlite3_finalize(st);
            if(result)ws_redis(1,cache_key,result);
            break;
        }
        sqlite3_finalize(st);
        if(!ws_meta(db,scope,revision,digest))break;
    }
end:
    if(db)sqlite3_close(db); /* rolls failed transactions back; Redis wasn't modified */
    return (char *)result;
}
#undef WS_TABLE
