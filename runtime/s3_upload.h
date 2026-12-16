/* Private S3 upload transport; net.c's libcurl initialization is shared. */
#define S3_PROXY 10004
#define S3_CUSTOMREQUEST 10036
#define S3_CONNECTTIMEOUT 78
#define S3_USERNAME 10173
#define S3_PASSWORD 10174
#define S3_AWS_SIGV4 10305
static struct {
    const char *endpoint, *bucket, *prefix, *access, *secret;
    char signer[64];
} upload_store;

static const char *upload_setting(const char *key) {
    const char *value = getenv(key);
    return value ? value : "";
}
static int upload_ascii(const char *text, size_t min, size_t max, const char *alphabet) {
    size_t n=strlen(text);
    return min<=n && n<=max && strspn(text,alphabet)==n;
}
static int upload_endpoint(const char *p) {
    const char *ascii="abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789";
    if (!strncmp(p,"http://127.0.0.1:",17)) {
        p+=16;
    } else if (!strncmp(p,"https://",8)) {
        p+=8;
        size_t n=strspn(p,"abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.-");
        if (!n || n>253 || !strchr(ascii,p[0]) || !strchr(ascii,p[n-1])) return 0;
        p+=n;
        if (!*p) return 1;
    } else return 0;
    if (*p++!=':') return 0;
    size_t n=strspn(p,"0123456789");
    if (!n || n>5 || p[n]) return 0;
    long port=strtol(p,NULL,10);
    return port>0 && port<=65535;
}

int pl_upload_s3_configure(void) {
    const char *mode=getenv("PLAIN_UPLOAD_BACKEND");
    if (!mode || !strcmp(mode,"local")) return 0;
    if (strcmp(mode,"s3")) pl_fail_kind("upload storage","PLAIN_UPLOAD_BACKEND must be local or s3.");
    const char *endpoint=upload_setting("PLAIN_UPLOAD_S3_ENDPOINT");
    const char *bucket=upload_setting("PLAIN_UPLOAD_S3_BUCKET");
    const char *prefix=upload_setting("PLAIN_UPLOAD_S3_PREFIX");
    const char *region=upload_setting("PLAIN_UPLOAD_S3_REGION");
    const char *access=upload_setting("PLAIN_UPLOAD_S3_ACCESS_KEY");
    const char *secret=upload_setting("PLAIN_UPLOAD_S3_SECRET_KEY");
    const char *lower="abcdefghijklmnopqrstuvwxyz0123456789";
    const char *identifier="abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_";
    if (!upload_endpoint(endpoint) ||
        !upload_ascii(bucket,3,63,"abcdefghijklmnopqrstuvwxyz0123456789.-") ||
        !strchr(lower,bucket[0]) || !strchr(lower,bucket[strlen(bucket)-1]) || strstr(bucket,"..") ||
        !upload_ascii(prefix,1,64,identifier) ||
        !upload_ascii(region,1,40,"abcdefghijklmnopqrstuvwxyz0123456789-") ||
        !upload_ascii(access,1,128,identifier) ||
        !*secret || strlen(secret)>256 || strpbrk(secret,"\r\n"))
        pl_fail_kind("upload storage","Invalid S3 upload configuration; use HTTPS or explicit 127.0.0.1 HTTP and set bucket, prefix, region, access key and secret.");
    pthread_once(&curl_once,net_start);
    CURL *probe=have_curl ? curl_easy_init() : NULL;
    int ok=probe && curl_easy_setopt(probe,S3_AWS_SIGV4,"aws:amz:us-east-1:s3")==CURLE_OK;
    if (probe) curl_easy_cleanup(probe);
    if (!ok) pl_fail_kind("upload storage","The S3 upload backend needs libcurl with AWS SigV4 support.");
    upload_store.endpoint=endpoint;
    upload_store.bucket=bucket;
    upload_store.prefix=prefix;
    upload_store.access=access;
    upload_store.secret=secret;
    snprintf(upload_store.signer,sizeof upload_store.signer,"aws:amz:%s:s3",region);
    return 1;
}

typedef struct { Buf *body; size_t limit; } UploadReply;
static size_t upload_reply(char *data,size_t size,size_t n,void *context) {
    UploadReply *r=context;
    if (r->body->n>r->limit || (size && n>(r->limit-r->body->n)/size)) return 0;
    size_t bytes=size*n;
    if (bytes) buf_put(r->body,data,bytes);
    return bytes;
}

/* The browser receives no bucket URL or credentials. Object keys derive
 * from the current visitor, never from a path supplied by the caller. */
static long upload_request(long long visitor,const char *name,const char *kind,const char *data,
                           size_t n,Buf *body,size_t limit) {
    if (!upload_store.endpoint || visitor<=0 || strlen(name)!=20 ||
        strspn(name,"0123456789ABCDEFGHJKMNPQRSTVWXYZ")!=16 ||
        (strcmp(name+16,".png") && strcmp(name+16,".jpg"))) return -1;
    char identity[32], owner[65], url[640];
    int id_len=snprintf(identity,sizeof identity,"%lld",visitor);
    if (id_len<1 || (size_t)id_len>=sizeof identity) return -1;
    /* Do not put the literal bearer cookie in the object's path. */
    pl_hmac_sha256_hex(upload_store.prefix,strlen(upload_store.prefix),
                       identity,(size_t)id_len,owner);
    int length=snprintf(url,sizeof url,"%s/%s/%s/%s/%s",upload_store.endpoint,
                        upload_store.bucket,upload_store.prefix,owner,name);
    if (length<0 || (size_t)length>=sizeof url) return -1;
    CURL *c=curl_easy_init();
    if (!c) return -1;
    UploadReply reply={body,limit};
    struct curl_slist *headers=NULL;
    long http=0, result=-1;
#define STORE_OPT(option,value) do { if (curl_easy_setopt(c,option,value)!=CURLE_OK) goto done; } while(0)
#define STORE_HDR(value) do { struct curl_slist *h=curl_slist_append(headers,value); \
    if (!h) goto done; headers=h; } while(0)
    STORE_OPT(CURLOPT_URL,url);
    STORE_OPT(S3_PROXY,"");
    STORE_OPT(CURLOPT_FOLLOWLOCATION,0L);
    STORE_OPT(CURLOPT_NOSIGNAL,1L);
    STORE_OPT(S3_CONNECTTIMEOUT,3L);
    STORE_OPT(CURLOPT_TIMEOUT,10L);
    STORE_OPT(S3_USERNAME,upload_store.access);
    STORE_OPT(S3_PASSWORD,upload_store.secret);
    STORE_OPT(S3_AWS_SIGV4,upload_store.signer);
    STORE_OPT(CURLOPT_WRITEDATA,&reply);
    STORE_OPT(CURLOPT_WRITEFUNCTION,upload_reply);
    if (data) {
        STORE_HDR(strcmp(kind,"png") ? "Content-Type: image/jpeg" : "Content-Type: image/png");
        STORE_HDR("If-None-Match: *");
        STORE_HDR("Expect:");
        STORE_OPT(CURLOPT_HTTPHEADER,headers);
        STORE_OPT(S3_CUSTOMREQUEST,"PUT");
        STORE_OPT(CURLOPT_POSTFIELDSIZE,(long)n);
        STORE_OPT(CURLOPT_POSTFIELDS,data);
    }
    if (curl_easy_perform(c)==CURLE_OK && curl_easy_getinfo(c,CURLINFO_RESPONSE_CODE,&http)==CURLE_OK)
        result=http;
done:
    curl_easy_cleanup(c);
    curl_slist_free_all(headers);
#undef STORE_HDR
#undef STORE_OPT
    return result;
}

int pl_upload_s3_put(long long visitor,const char *name,const char *kind,const char *data,size_t n) {
    Buf body={0};
    long code=upload_request(visitor,name,kind,data,n,&body,32768);
    return code>=200 && code<300;
}
int pl_upload_s3_get(long long visitor,const char *name,Buf *body,size_t limit) {
    long code=upload_request(visitor,name,NULL,NULL,0,body,limit);
    if (code==200) return 1;
    if (code==403 || code==404) return 0;
    return -1;
}
