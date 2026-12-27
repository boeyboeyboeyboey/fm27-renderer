// Stored light for one stadium: the sky, sun and lamp light that bounced at least once and the lamps of the stands, per place and direction, packed for UE5's
// volumetric lightmap. Works out several kinds of light (weathers) at once: the rays are the same, only the brightness differs.
//   bake <folder> <stadium> <stadium.glb> <threads> <kind,kind,...> [<kind,kind,...> ...]
// A group quick:<kind> comes out in a fraction of the time, from fewer rays, as <stadium>_<kind>.rough. It goes when the .bin is there.
// Until it is done twice the threads work, somebody is waiting for it.
// Reads <folder>/Parts/<stadium>.parts, <stadium>.crowd and Kinds/<kind>.light and .sky, writes <stadium>_<kind>.bin. The kinds of
// one group must share the sun's direction. own:<kind> stands for Kinds/<stadium>_<kind>: lamps of this stadium only.
// Built and set up by bake_stadium.py, started by FM27LiveBridgeActor_StoredLight.cpp.
#define NOMINMAX
#include <windows.h>
#include <vector>
#include <string>
#include <cstdio>
#include <cstdint>
#include <cstdarg>
#include <cmath>
#include <cstring>
#include <cstdlib>
#include <algorithm>
#include <chrono>
#include <filesystem>
#include <omp.h>
#include <intrin.h>
#include <immintrin.h>
struct V{float x,y,z;}; static V operator+(V a,V b){return{a.x+b.x,a.y+b.y,a.z+b.z};} static V operator-(V a,V b){return{a.x-b.x,a.y-b.y,a.z-b.z};}
static V operator*(V a,float s){return{a.x*s,a.y*s,a.z*s};} static V operator*(V a,V b){return{a.x*b.x,a.y*b.y,a.z*b.z};} static float dot(V a,V b){return a.x*b.x+a.y*b.y+a.z*b.z;}
static V cross(V a,V b){return{a.y*b.z-a.z*b.y,a.z*b.x-a.x*b.z,a.x*b.y-a.y*b.x};} static V norm(V a){float l=std::sqrt(dot(a,a));return l>0?a*(1/l):V{0,0,1};}
struct Tri{V a,e1,e2;}; struct Node{V lo;int first;V hi;int n;};      // n = 0: inner node, children at first and first+1
static std::vector<Tri> T; static std::vector<V> Col,Nrm; static std::vector<Node> N; static std::vector<uint8_t> Person;
static void build(std::vector<V>&lo,std::vector<V>&hi,std::vector<int>&id){
    N.reserve(id.size()*2); N.push_back({}); struct J{int node,b,e;}; std::vector<J> st{{0,0,(int)id.size()}};
    auto mn=[](V a,V b){return V{std::min(a.x,b.x),std::min(a.y,b.y),std::min(a.z,b.z)};}; auto mx=[](V a,V b){return V{std::max(a.x,b.x),std::max(a.y,b.y),std::max(a.z,b.z)};};
    auto area=[](V l,V h){V d=h-l;return d.x*d.y+d.y*d.z+d.z*d.x;};
    while(!st.empty()){ J j=st.back();st.pop_back(); V l{1e9f,1e9f,1e9f},h{-1e9f,-1e9f,-1e9f},cl=l,ch=h;
        for(int i=j.b;i<j.e;i++){int t=id[i];l=mn(l,lo[t]);h=mx(h,hi[t]);V c=(lo[t]+hi[t])*.5f;cl=mn(cl,c);ch=mx(ch,c);}
        N[j.node].lo=l;N[j.node].hi=h; int n=j.e-j.b; if(n<=4){N[j.node].first=j.b;N[j.node].n=n;continue;}
        int bax=-1,bs=0;float best=1e30f; const int K=16;
        for(int ax=0;ax<3;ax++){ float c0=(&cl.x)[ax],c1=(&ch.x)[ax]; if(c1-c0<1e-3f)continue; V bl[K],bh[K];int bn[K]={}; for(int k=0;k<K;k++){bl[k]={1e9f,1e9f,1e9f};bh[k]={-1e9f,-1e9f,-1e9f};}
            float s=K/(c1-c0)*.9999f; for(int i=j.b;i<j.e;i++){int t=id[i];int k=(int)((((&lo[t].x)[ax]+(&hi[t].x)[ax])*.5f-c0)*s);k=std::min(std::max(k,0),K-1);bn[k]++;bl[k]=mn(bl[k],lo[t]);bh[k]=mx(bh[k],hi[t]);}
            float ra[K];int rn[K];V rl{1e9f,1e9f,1e9f},rh{-1e9f,-1e9f,-1e9f};int c=0; for(int k=K-1;k>0;k--){rl=mn(rl,bl[k]);rh=mx(rh,bh[k]);c+=bn[k];ra[k]=area(rl,rh);rn[k]=c;}
            rl={1e9f,1e9f,1e9f};rh={-1e9f,-1e9f,-1e9f};c=0; for(int k=1;k<K;k++){rl=mn(rl,bl[k-1]);rh=mx(rh,bh[k-1]);c+=bn[k-1]; if(!c||!rn[k])continue; float cost=area(rl,rh)*c+ra[k]*rn[k]; if(cost<best){best=cost;bax=ax;bs=k;}}}
        int m; if(bax<0){m=(j.b+j.e)/2;} else { float c0=(&cl.x)[bax],s=K/((&ch.x)[bax]-c0)*.9999f; m=(int)(std::partition(id.begin()+j.b,id.begin()+j.e,[&](int t){int k=(int)((((&lo[t].x)[bax]+(&hi[t].x)[bax])*.5f-c0)*s);return std::min(std::max(k,0),K-1)<bs;})-id.begin()); if(m==j.b||m==j.e)m=(j.b+j.e)/2;}
        int c=(int)N.size(); N.push_back({});N.push_back({}); N[j.node].first=c;N[j.node].n=0; st.push_back({c,j.b,m});st.push_back({c+1,m,j.e}); } }
struct Hit{float t;int tri;};
static bool trace(V o,V d,float tmax,Hit*h,bool any,bool solid=false){ V inv{1/(std::fabs(d.x)>1e-9f?d.x:1e-9f),1/(std::fabs(d.y)>1e-9f?d.y:1e-9f),1/(std::fabs(d.z)>1e-9f?d.z:1e-9f)}; int st[64],sp=0,c=0; float t=tmax;int hit=-1;
    auto box=[&](const Node&n){float a=(n.lo.x-o.x)*inv.x,b=(n.hi.x-o.x)*inv.x,l=std::min(a,b),u=std::max(a,b);a=(n.lo.y-o.y)*inv.y;b=(n.hi.y-o.y)*inv.y;l=std::max(l,std::min(a,b));u=std::min(u,std::max(a,b));a=(n.lo.z-o.z)*inv.z;b=(n.hi.z-o.z)*inv.z;l=std::max(l,std::min(a,b));u=std::min(u,std::max(a,b));return (u>=std::max(l,0.f)&&l<t)?std::max(l,0.f):1e30f;};
    for(;;){ const Node&n=N[c]; if(n.n){ for(int i=n.first;i<n.first+n.n;i++){if(solid&&Person[i]==1)continue;const Tri&k=T[i];V p=cross(d,k.e2);float det=dot(k.e1,p);if(std::fabs(det)<1e-9f)continue;float f=1/det;V s=o-k.a;float u=dot(s,p)*f;if(u<0||u>1)continue;V q=cross(s,k.e1);float v=dot(d,q)*f;if(v<0||u+v>1)continue;float r=dot(k.e2,q)*f;if(r>.5f&&r<t){t=r;hit=i;if(any)return true;}} if(!sp)break;c=st[--sp]; }
        else{ float a=box(N[n.first]),b=box(N[n.first+1]); int x=n.first,y=n.first+1; if(a>b){std::swap(a,b);std::swap(x,y);} if(a>1e29f){if(!sp)break;c=st[--sp];}else{if(b<1e29f)st[sp++]=y;c=x;} } }
    if(hit<0)return false; if(h){h->t=t;h->tri=hit;} return true; }
static void sh(V d,float*y){ y[0]=.282095f;y[1]=-.488603f*d.y;y[2]=.488603f*d.z;y[3]=-.488603f*d.x;y[4]=1.092548f*d.x*d.y;y[5]=-1.092548f*d.y*d.z;y[6]=.315392f*(3*d.z*d.z-1);y[7]=-1.092548f*d.x*d.z;y[8]=.546274f*(d.x*d.x-d.y*d.y); }
static const float PI=3.14159265f; static const int MAXK=5, QuickRays=36, QuickBounce=16;
struct Kind{std::string name;bool snow;V toSun,sun;int shadow;float stands;std::vector<V> sky;std::vector<V> rayFar,rayNear;}; static std::vector<Kind> Kinds; static int K;
struct Lamp{V at,aim;float radius,cosIn,cosOut;int square;float fade;int shadow,ies;V power[MAXK];float most;bool soft;V shown[MAXK];float given;/* the part that is not lit live */}; static std::vector<Lamp> Lamps;
static float beam(float c){ static const float K[19]={1,.995f,.985f,.97f,.95f,.925f,.895f,.86f,.815f,.76f,.695f,.615f,.52f,.41f,.28f,.14f,.04f,.005f,0}; float a=std::acos(std::min(1.f,std::max(-1.f,c)))*57.29578f/5; if(a>=18)return 0; int i=(int)a; return K[i]+(K[i+1]-K[i])*(a-i); }
// Direction to a lamp, distance and how much of its light goes this way.
static float reach(const Lamp&l,V p,V&d,float&r){ d=l.at-p; float q=dot(d,d); r=std::sqrt(q); if(r>=l.radius)return 0; d=d*(1/r);
    float a=-dot(d,l.aim),s=std::min(1.f,std::max(0.f,(a-l.cosOut)/(l.cosIn-l.cosOut))); if(s<=0)return 0; s*=s; float w=q/(l.radius*l.radius);
    if(l.square){w=1-w*w;s*=w*w*1e4f/q*.6f;/* set against the ray-traced night */}else s*=std::pow(1-w,l.fade); if(l.ies)s*=beam(a); return s; }
static void lamps(V p,V n,V*e){ for(int k=0;k<K;k++)e[k]={0,0,0}; for(const Lamp&l:Lamps){ V d;float r,s=reach(l,p,d,r); if(s>0)s*=dot(n,d); if(s<=0||s*l.most<.01f)continue; if(l.shadow&&trace(p+n*1.5f,d,r-60,nullptr,true,l.soft))continue;
        for(int k=0;k<K;k++)e[k]=e[k]+l.power[k]*s; } }
// The lamps that light the stands in a match: rows along all four sides, from low enough to reach under a tier to high enough for
// the top one, turned away from the pitch. They are only here, not in the game, so their direct light is stored too. People do not
// shade each other from them. A ground's own lamps are unknown, so all have the same.
static void standLamps(){ auto add=[](float x,float y,float ax,float ay){ for(float z:{500.f,1200.f,2000.f,2800.f}){ Lamp l{}; l.at={x,y,z};l.aim=norm({ax,ay,-.27f});l.radius=9000;l.cosIn=.7f;l.cosOut=.17f;l.fade=2;l.shadow=1;l.soft=true;
            for(int k=0;k<K;k++){l.power[k]=V{.947f,.973f,1}*(Kinds[k].stands/16);l.most=std::max(l.most,l.power[k].z);} if(l.most>0)Lamps.push_back(l); } };
    for(int s=-1;s<2;s+=2){ for(int i=-3;i<4;i++)add(i*1600.f,s*3900.f,0,(float)s); for(int i=-2;i<3;i++)add(s*5700.f,i*1500.f,(float)s,0); for(int t=-1;t<2;t+=2)add(s*5700.f,t*3900.f,(float)s,(float)t); } }
// Set against the ray-traced look, which bounces more and less green light than the real surfaces (grass .06 .10 .03, crowd .14 .11 .10)
// and lets the grass see about twice as much sky as the roof leaves open.
static const V GrassBounce{.18f,.17f,.13f}, CrowdBounce{.36f,.27f,.22f}; static const float GrassSky=1.8f; static const V SnowBounce{.28f,.28f,.27f};
static V sky(const Kind&kind,V d){ if(d.z<-.02f)return{0,0,0}; float x=std::fabs(d.x),y=std::fabs(d.y),z=std::fabs(d.z);int f;float u,v,m; if(x>=y&&x>=z){m=x;f=d.x>0?0:1;u=d.x>0?-d.z:d.z;v=-d.y;}else if(y>=z){m=y;f=d.y>0?2:3;u=d.x;v=d.y>0?d.z:-d.z;}else{m=z;f=d.z>0?4:5;u=d.z>0?d.x:-d.x;v=-d.y;}
        int i=std::min(15,(int)((u/m*.5f+.5f)*16)),j=std::min(15,(int)((v/m*.5f+.5f)*16)); return kind.sky[f*256+j*16+i]; }
static std::vector<V> dirs(int n){ std::vector<V> r(n);for(int i=0;i<n;i++){float z=1-(2*i+1.f)/n,a=i*2.39996323f,s=std::sqrt(1-z*z);r[i]={s*std::cos(a),s*std::sin(a),z};}return r; }
// Three colours in 4 bytes with a shared exponent, up to 260,000 lux.
static uint32_t pack(V v){ float m=std::min(65000.f,std::max({v.x,v.y,v.z,0.f})*.25f); if(m<1e-5f)return 0; int e;std::frexp(m,&e);e=std::max(e,-15);float s=std::ldexp(.25f,9-e);auto q=[&](float a){return (uint32_t)std::min(511.f,std::max(a,0.f)*s+.5f);};return q(v.x)|q(v.y)<<9|q(v.z)<<18|(uint32_t)(e+15)<<27; }
static V unpack(uint32_t q){ float s=std::ldexp(4.f,(int)(q>>27)-15-9);return{(q&511)*s,(q>>9&511)*s,(q>>18&511)*s}; }
static std::vector<uint32_t> LampCache,Cache; static std::vector<uint8_t> LampHave,Have; static std::vector<V> HD;      // per triangle, side and kind
// Under cloud the game draws the sun without shadows. In the ray-traced look such light bounces off what is near and in the picture,
// but hardly reaches the roof from the rows far below it: set against overcast, twice the light close by and none from 10 m on.
// Beams right under the roof (shaded from less than 3 m away) stay dark, they lit the roof in smudges.
static const float NearSun=2, NearReach=1000;
static void direct(V p,V n,int tri,int side,float away,V*e){ size_t t=(size_t)tri*2+side; if(LampHave[t])for(int k=0;k<K;k++)e[k]=unpack(LampCache[t*K+k]);
    else{lamps(T[tri].a+(T[tri].e1+T[tri].e2)*(1/3.f),n,e);for(int k=0;k<K;k++)LampCache[t*K+k]=pack(e[k]);_ReadWriteBarrier();LampHave[t]=1;}
    float c=dot(n,Kinds[0].toSun); if(c<=0)return; int lit=-1,under=-1; for(int k=0;k<K;k++){const Kind&s=Kinds[k];if(s.sun.x<=0)continue;float w=1;if(lit<0)lit=!trace(p+n*1.5f,s.toSun,1e6f,nullptr,true);if(!lit){w=s.shadow?0:NearSun*std::max(0.f,1-away/NearReach);if(w<=0)continue;if(under<0)under=trace(p+n*1.5f,s.toSun,300,nullptr,true,true);if(under)continue;}e[k]=e[k]+s.sun*(c*w);} }
// What a triangle gives back: under snow (weather 5) about a quarter of the pitch is white.
static V colour(int tri,const Kind&k){return k.snow&&Person[tri]==2?SnowBounce:Col[tri];}
static void indirect(int tri,int side,V n,V*e){ size_t t=(size_t)tri*2+side; if(Have[t]){for(int k=0;k<K;k++)e[k]=unpack(Cache[t*K+k]);return;} V p=T[tri].a+(T[tri].e1+T[tri].e2)*(1/3.f)+n*2.f; for(int k=0;k<K;k++)e[k]={0,0,0}; float w=0;
    for(size_t r=0;r<HD.size();r++){V d=HD[r];float c=dot(d,n);if(c<=0)continue;w+=c;Hit h;if(!trace(p,d,1e6f,&h,false))for(int k=0;k<K;k++)e[k]=e[k]+Kinds[k].rayNear[r]*c;else{V m=Nrm[h.tri],a[MAXK];int z=dot(m,d)>0;if(z)m=m*-1.f;direct(p+d*h.t,m,h.tri,z,1e9f,a);for(int k=0;k<K;k++)e[k]=e[k]+colour(h.tri,Kinds[k])*a[k]*(c/PI);}}
    for(int k=0;k<K;k++){e[k]=e[k]*(w>0?PI/w:0);Cache[t*K+k]=pack(e[k]);} _ReadWriteBarrier(); Have[t]=1; }
struct Vox{ float c[3][9]; };
static uint16_t half(float a){return (uint16_t)_mm_cvtsi128_si32(_mm_cvtps_ph(_mm_set_ss(a),0));} static float full(uint16_t a){return _mm_cvtss_f32(_mm_cvtph_ps(_mm_cvtsi32_si128(a)));}
static int PitchTris,StadiumTris;      // the pitch starts at the first, people at the second
static std::string Folder; static std::chrono::steady_clock::time_point T0; static double sec(){return std::chrono::duration<double>(std::chrono::steady_clock::now()-T0).count();}
static void say(const char*f,...){ char b[600];va_list a;va_start(a,f);vsnprintf(b,sizeof b,f,a);va_end(a);printf("%6.1f s %s\n",sec(),b);fflush(stdout);static bool first=true;if(FILE*l=fopen((Folder+"/bake.log").c_str(),first?"w":"a")){fprintf(l,"%6.1f s %s\n",sec(),b);fclose(l);}first=false; }
static int fail(const char*what,const std::string&which){say("STOPPED: %s %s",what,which.c_str());return 1;}
#pragma pack(push,1)
struct Part{ uint64_t pos,idx; uint32_t idxBytes,tris; float col[3],m[9],t[3]; };       // written by bake_stadium.py
#pragma pack(pop)
static bool readKind(Kind&k,std::vector<Lamp>&all,int me,const std::string&id){
    std::string f=Folder+"/Kinds/"+k.name; if(!k.name.rfind("own:",0)){k.name=k.name.substr(4);f=Folder+"/Kinds/"+id+"_"+k.name;} FILE*in=fopen((f+".light").c_str(),"r"); if(!in)return false;
    bool ok=fscanf(in,"%f %f %f %f %f %f %d %f",&k.toSun.x,&k.toSun.y,&k.toSun.z,&k.sun.x,&k.sun.y,&k.sun.z,&k.shadow,&k.stands)==8; Lamp l{}; V w; char line[512]; float direct; fgets(line,sizeof line,in);
    while(ok&&fgets(line,sizeof line,in)&&(direct=0,sscanf(line,"%f %f %f %f %f %f %f %f %f %f %f %f %d %f %d %d %f",&l.at.x,&l.at.y,&l.at.z,&l.aim.x,&l.aim.y,&l.aim.z,&l.radius,&l.cosIn,&l.cosOut,&w.x,&w.y,&w.z,&l.square,&l.fade,&l.shadow,&l.ies,&direct)>=16)){
        // The same lamp in another weather is one lamp with another brightness.
        Lamp*same=nullptr; for(Lamp&o:all)if(!memcmp(&o.at,&l.at,sizeof(V)*2)&&o.radius==l.radius&&o.cosIn==l.cosIn&&o.cosOut==l.cosOut&&o.square==l.square&&o.fade==l.fade&&o.shadow==l.shadow&&o.ies==l.ies)same=&o;
        if(!same){for(int i=0;i<MAXK;i++)l.power[i]=l.shown[i]={0,0,0};l.most=l.given=0;all.push_back(l);same=&all.back();} same->power[me]=w;same->shown[me]=w*direct;same->given=std::max({same->given,w.x*direct,w.z*direct});same->most=std::max({same->most,w.x,w.z}); }
    fclose(in); k.sky.resize(1536); in=fopen((f+".sky").c_str(),"rb"); if(!in)return false; ok=ok&&fread(k.sky.data(),12,1536,in)==1536; fclose(in); return ok; }
// About half the size on disk, read as before and as fast. Windows does the rest (NTFS only, fails quietly elsewhere).
static void shrink(const std::string&file){ HANDLE h=CreateFileA(file.c_str(),GENERIC_READ|GENERIC_WRITE,FILE_SHARE_READ|FILE_SHARE_DELETE,nullptr,OPEN_EXISTING,0,nullptr); if(h==INVALID_HANDLE_VALUE)return;
    if(HMODULE m=LoadLibraryA("wofutil.dll"))if(auto set=(HRESULT(WINAPI*)(HANDLE,ULONG,PVOID,ULONG))GetProcAddress(m,"WofSetFileDataLocation")){ULONG how[2]={3,0};set(h,2,how,sizeof how);} CloseHandle(h); }
// The oldest files go when all together take more than 10 GB. The plugin renews a file's date when it uses it.
static void tidy(const std::string&keep){ namespace fs=std::filesystem; struct F{fs::file_time_type at;fs::path p;uint64_t size;}; std::vector<F> all;uint64_t sum=0; std::error_code e;
    for(auto&d:fs::directory_iterator(Folder,e)){if(d.path().extension()==".tmp")fs::remove(d.path(),e);/* of a run that was stopped */if(d.path().extension()==".bin"||d.path().extension()==".rough"){DWORD hi=0,lo=GetCompressedFileSizeW(d.path().c_str(),&hi);uint64_t s=(uint64_t)hi<<32|lo;all.push_back({d.last_write_time(e),d.path(),s});sum+=s;}}
    std::sort(all.begin(),all.end(),[](const F&a,const F&b){return a.at<b.at;}); for(const F&f:all){if(sum<=10ull<<30)break;if(f.p.filename().string().rfind(keep+"_",0)==0)continue;if(fs::remove(f.p,e)){sum-=f.size;say("removed %s to make room",f.p.filename().string().c_str());}} }
int main(int ac,char**av){ T0=std::chrono::steady_clock::now(); if(ac<6){printf("bake <folder> <stadium> <stadium.glb> <threads> <kind,kind,...> ...\n");return 1;}
    Folder=av[1]; const std::string id=av[2]; const int threads=std::max(1,atoi(av[4])); omp_set_num_threads(!strncmp(av[5],"quick:",6)?std::max(threads,std::min(threads*2,omp_get_num_procs()*2/3)):threads); SetPriorityClass(GetCurrentProcess(),IDLE_PRIORITY_CLASS);
    std::vector<V> v,c; 
    { // the stadium's triangles, straight from the file the game loads
        FILE*f=fopen((Folder+"/Parts/"+id+".parts").c_str(),"rb"); uint64_t size=0;uint32_t count=0; if(!f)return fail("no list of parts for",id); bool ok=fread(&size,8,1,f)==1&&fread(&count,4,1,f)==1&&count<1000000; std::vector<Part> parts(ok?count:0); ok=ok&&fread(parts.data(),sizeof(Part),count,f)==count; fclose(f); if(!ok)return fail("bad list of parts for",id);
        HANDLE h=CreateFileA(av[3],GENERIC_READ,FILE_SHARE_READ|FILE_SHARE_WRITE|FILE_SHARE_DELETE,nullptr,OPEN_EXISTING,FILE_FLAG_RANDOM_ACCESS,nullptr); LARGE_INTEGER have{}; if(h==INVALID_HANDLE_VALUE||!GetFileSizeEx(h,&have)||(uint64_t)have.QuadPart!=size)return fail("another version of the stadium file:",av[3]);
        HANDLE map=CreateFileMappingA(h,nullptr,PAGE_READONLY,0,0,nullptr); const uint8_t*data=map?(const uint8_t*)MapViewOfFile(map,FILE_MAP_READ,0,0,0):nullptr; if(!data)return fail("cannot read",av[3]); size_t n=0; for(const Part&p:parts)n+=p.tris; v.reserve(n*3+6);c.reserve(n+2);
        for(const Part&p:parts){ if(p.idx+(uint64_t)p.tris*3*p.idxBytes>size)return fail("bad list of parts for",id); for(uint32_t t=0;t<p.tris;t++){ V q[3];bool good=true; for(int k=0;k<3;k++){ const uint8_t*a=data+p.idx+((size_t)t*3+k)*p.idxBytes; uint32_t i=p.idxBytes==1?*a:p.idxBytes==2?*(const uint16_t*)a:*(const uint32_t*)a; if(p.pos+(uint64_t)i*12+12>size)return fail("bad list of parts for",id);
                float l[3];memcpy(l,data+p.pos+(size_t)i*12,12); q[k]={p.m[0]*l[0]+p.m[1]*l[1]+p.m[2]*l[2]+p.t[0],p.m[3]*l[0]+p.m[4]*l[1]+p.m[5]*l[2]+p.t[1],p.m[6]*l[0]+p.m[7]*l[1]+p.m[8]*l[2]+p.t[2]}; good=good&&std::isfinite(q[k].x+q[k].y+q[k].z); }
                if(good){v.insert(v.end(),q,q+3);c.push_back({p.col[0],p.col[1],p.col[2]});} } }
        UnmapViewOfFile(data);CloseHandle(map);CloseHandle(h);
        V a{-5800,-3900,0},b{5800,-3900,0},d{5800,3900,0},g{-5800,3900,0}; for(V q:{a,b,d,a,d,g})v.push_back(q); c.push_back(GrassBounce);c.push_back(GrassBounce); }       // our own pitch, the stadium's is hidden
    int n=(int)c.size();
    {std::vector<V> w;std::vector<V> k;w.reserve(v.size());for(int i=0;i<n;i++){if(i==n-2)PitchTris=(int)k.size();struct P{V a,b,c;};std::vector<P> st{{v[i*3],v[i*3+1],v[i*3+2]}};while(!st.empty()){P t=st.back();st.pop_back();V ab=t.b-t.a,bc=t.c-t.b,ca=t.a-t.c;float x=dot(ab,ab),y=dot(bc,bc),z=dot(ca,ca),m=std::max({x,y,z});if(m<=600.f*600.f||!(m<1e12f)){w.push_back(t.a);w.push_back(t.b);w.push_back(t.c);k.push_back(c[i]);continue;}if(m==x){V h=(t.a+t.b)*.5f;st.push_back({t.a,h,t.c});st.push_back({h,t.b,t.c});}else if(m==y){V h=(t.b+t.c)*.5f;st.push_back({t.a,t.b,h});st.push_back({t.a,h,t.c});}else{V h=(t.c+t.a)*.5f;st.push_back({t.a,t.b,h});st.push_back({h,t.b,t.c});}}}
        v.swap(w);c.swap(k);StadiumTris=n=(int)c.size();}
    if(FILE*f=fopen((Folder+"/"+id+".crowd").c_str(),"rb")){V k[8];static const int F[12][3]={{0,1,3},{0,3,2},{4,7,5},{4,6,7},{0,5,1},{0,4,5},{2,3,7},{2,7,6},{0,2,6},{0,6,4},{1,5,7},{1,7,3}}; int people=0;
        while(fread(k,12,8,f)==8){V m{0,0,0};for(V q:k)m=m+q*.125f;V up=(k[4]-k[0]);for(int i=0;i<8;i++){V q=k[i]-m;float a=dot(q,up)/dot(up,up);V side=q-up*a;q=m+up*(i<4?-.42f:.46f)+side*.7f;k[i]=q;}
            for(auto&t:F){for(int j:t)v.push_back(k[j]);c.push_back(CrowdBounce);}people++;} fclose(f);n=(int)c.size();say("%d people",people);}
    { std::vector<V> lo(n),hi(n);std::vector<int> id2(n);for(int i=0;i<n;i++){id2[i]=i;V a=v[i*3],b=v[i*3+1],d=v[i*3+2];lo[i]={std::min({a.x,b.x,d.x}),std::min({a.y,b.y,d.y}),std::min({a.z,b.z,d.z})};hi[i]={std::max({a.x,b.x,d.x}),std::max({a.y,b.y,d.y}),std::max({a.z,b.z,d.z})};} build(lo,hi,id2); T.resize(n);Col.resize(n);Nrm.resize(n);Person.resize(n);for(int i=0;i<n;i++){int k=id2[i];Person[i]=k>=StadiumTris?1:k>=PitchTris?2:0;T[i]={v[k*3],v[k*3+1]-v[k*3],v[k*3+2]-v[k*3]};Col[i]=c[k];Nrm[i]=norm(cross(T[i].e1,T[i].e2));} }
    v=std::vector<V>();c=std::vector<V>(); say("%d triangles",n);
    // Two sizes of brick: 4 m with a value every metre around what can be seen, 16 m with a value every 4 m elsewhere. One layer of values lies 5 cm above the grass.
    const float hF=100; const int CX=17,CY=13,CZ=5; const V O{-13600,-10400,-1595}; const int IX=CX*4,IY=CY*4,IZ=CZ*4;
    std::vector<uint8_t> mark(IX*IY*IZ); auto B=[&](V p,int*q){q[0]=(int)std::floor((p.x-O.x)/400);q[1]=(int)std::floor((p.y-O.y)/400);q[2]=(int)std::floor((p.z-O.z)/400);return q[0]>=0&&q[1]>=0&&q[2]>=0&&q[0]<IX&&q[1]<IY&&q[2]<IZ;};
    for(int i=0;i<n;i++){ const Tri&t=T[i]; if(Person[i]!=1&&std::fabs(t.a.z)<1&&std::fabs(t.a.z+t.e1.z)<1&&std::fabs(t.a.z+t.e2.z)<1)continue; float L=std::max({std::sqrt(dot(t.e1,t.e1)),std::sqrt(dot(t.e2,t.e2)),std::sqrt(dot(t.e2-t.e1,t.e2-t.e1))}); int k=(int)(L/90)+1;
        for(int a=0;a<=k;a++)for(int b=0;a+b<=k;b++){V p=t.a+t.e1*((float)a/k)+t.e2*((float)b/k);for(int s=0;s<8;s++){int q[3];if(B(p+V{s&1?45.f:-45.f,s&2?45.f:-45.f,s&4?45.f:-45.f},q))mark[(q[2]*IY+q[1])*IX+q[0]]=1;}} }
    // The pitch and what lies around it: players and ball must not cross from one size of brick to the other. Two layers of bricks: the grass reads the one below 5 cm.
    std::vector<uint8_t> must(mark.size()); for(int y=0;y<IY;y++)for(int x=0;x<IX;x++)if(std::fabs(O.x+x*400.f+200)<6600&&std::fabs(O.y+y*400.f+200)<4800)for(int z=3;z<5;z++)must[(z*IY+y)*IX+x]=mark[(z*IY+y)*IX+x]=1;
    std::vector<V> eyes; for(float x:{-6000.f,-3000.f,0.f,3000.f,6000.f})for(float y:{-4200.f,-1500.f,1500.f,4200.f})for(float z:{200.f,1400.f,2800.f})eyes.push_back({x,y,z}); for(float x:{-4000.f,0.f,4000.f})for(float y:{-8000.f,8000.f})eyes.push_back({x,y,2600});
    auto seen=[&](V p){for(V e:eyes){V d=e-p;float l=std::sqrt(dot(d,d));if(l<1||!trace(p,d*(1/l),l,nullptr,true))return true;}return false;};
    auto count=[&](V p){int c=0;for(size_t i=0;i<eyes.size();i+=2){V d=eyes[i]-p;float l=std::sqrt(dot(d,d));if(l<1||!trace(p,d*(1/l),l,nullptr,true))c++;}return c;};
    std::vector<int> fine; for(int i=0;i<(int)mark.size();i++)if(mark[i])fine.push_back(i); int all=(int)fine.size(); std::vector<uint8_t> keep(all);
    #pragma omp parallel for schedule(dynamic,64)
    for(int i=0;i<all;i++){int b=fine[i];V p{O.x+(b%IX)*400.f,O.y+(b/IX%IY)*400.f,O.z+(b/IX/IY)*400.f};keep[i]=must[b];for(int s=0;s<27&&!keep[i];s++)keep[i]=seen(p+V{30+s%3*170.f,30+s/3%3*170.f,30+s/9*170.f});}
    {std::vector<int> k;for(int i=0;i<all;i++)if(keep[i])k.push_back(fine[i]);else mark[fine[i]]=0;fine=k;}
    // lattice points used by the bricks
    const int FX=IX*4+1,FY=IY*4+1,FZ=IZ*4+1,GX=CX*4+1,GY=CY*4+1,GZ=CZ*4+1; std::vector<int> idx((size_t)FX*FY*FZ,-1); std::vector<int> pts;
    for(int b:fine){int x=b%IX*4,y=b/IX%IY*4,z=b/IX/IY*4;for(int k=0;k<125;k++){int q=((z+k/25)*FY+y+k/5%5)*FX+x+k%5;if(idx[q]<0){idx[q]=(int)pts.size();pts.push_back(q);}}}
    int nf=(int)pts.size(), total=nf+GX*GY*GZ; std::vector<V> pos(total);
    for(int i=0;i<nf;i++){int q=pts[i];pos[i]={O.x+(q%FX)*hF,O.y+(q/FX%FY)*hF,O.z+(q/FX/FY)*hF};} for(int i=0;i<total-nf;i++)pos[nf+i]={O.x+(i%GX)*400.f,O.y+(i/GX%GY)*400.f,O.z+(i/GX/GY)*400.f};
    std::vector<uint8_t> onGrass(total);for(int i=0;i<total;i++)onGrass[i]=std::fabs(pos[i].z-5)<1;
    say("%d of %d fine bricks kept, %d places",(int)fine.size(),all,total);
    // On a surface: step to the side people see. How many viewpoints see a place decides later which places count.
    std::vector<float> seenBy(total);
    #pragma omp parallel for schedule(dynamic,256)
    for(int i=0;i<total;i++){ V p=pos[i]; int own=count(p);
        for(int k=0;k<13;k++){static const float A[13][3]={{1,0,0},{0,1,0},{0,0,1},{.7f,.7f,0},{.7f,-.7f,0},{.7f,0,.7f},{.7f,0,-.7f},{0,.7f,.7f},{0,.7f,-.7f},{.6f,.6f,.6f},{.6f,.6f,-.6f},{.6f,-.6f,.6f},{-.6f,.6f,.6f}};V d{A[k][0],A[k][1],A[k][2]};Hit h;
            if(std::fabs(p.z-5)>1&&trace(p-d*8,d,16,&h,false,true)){V m=Nrm[h.tri],s=p-d*8+d*h.t,a=s+m*15,b=s-m*15;int ca=count(a),cb=count(b);p=ca>=cb?a:b;own=std::max(ca,cb);pos[i]=p;break;}}
        seenBy[i]=(float)own; }
    // Which of the six places next to it a place can see, away from the crowd and not across the grass layer: for evening out the rays' noise.
    std::vector<uint8_t> link(nf);
    { std::vector<uint8_t> people(idx.size()); for(int i=0;i<n;i++)if(Person[i]==1){V p=T[i].a;int x=(int)std::lround((p.x-O.x)/hF),y=(int)std::lround((p.y-O.y)/hF),z=(int)std::lround((p.z-O.z)/hF);for(int k=0;k<27;k++){int a=x+k%3-1,b=y+k/3%3-1,c=z+k/9-1;if(a>=0&&b>=0&&c>=0&&a<FX&&b<FY&&c<FZ)people[((size_t)c*FY+b)*FX+a]=1;}}
    #pragma omp parallel for schedule(dynamic,1024)
    for(int i=0;i<nf;i++){ int q=pts[i],x=q%FX,y=q/FX%FY,z=q/FX/FY; if(people[q])continue;
        for(int k=0;k<6;k++){int nx=x+(k==0)-(k==1),ny=y+(k==2)-(k==3),nz=z+(k==4)-(k==5);if(nx<0||ny<0||nz<0||nx>=FX||ny>=FY||nz>=FZ)continue;int g=idx[((size_t)nz*FY+ny)*FX+nx];if(g<0||(k>3&&(std::fabs(pos[i].z-5)<1||std::fabs(pos[g].z-5)<1)))continue;V d=pos[g]-pos[i];float l=std::sqrt(dot(d,d));if(!trace(pos[i],d*(1/l),l,nullptr,true))link[i]|=1<<k;} } }
    // A place behind a wall, under a step or on top of a thin roof would spoil the side people see: it takes the light of the
    // places next to it that are seen from far more viewpoints, if something solid lies between.
    struct Fix{int at,n,from[26];float w[26];}; std::vector<Fix> fixes[2];
    for(auto&fix:fixes){ std::vector<float> old=seenBy;
    #pragma omp parallel for schedule(dynamic,1024)
    for(int i=0;i<total;i++){ float own=old[i]; if(own>12)continue; bool co=i>=nf; int q=co?i-nf:pts[i],X=co?GX:FX,YY=co?GY:FY,Z=co?GZ:FZ,x=q%X,y=q/X%YY,z=q/X/YY; Fix a;a.at=i;a.n=0;float w=0,best=0;
        for(int k=0;k<27;k++){int nx=x+k%3-1,ny=y+k/3%3-1,nz=z+k/9-1;if(nx<0||ny<0||nz<0||nx>=X||ny>=YY||nz>=Z)continue;int m=(nz*YY+ny)*X+nx;m=co?nf+m:idx[m];if(m<0||m==i||old[m]<own*2+2)continue;V d=pos[m]-pos[i];float l=std::sqrt(dot(d,d));if(!trace(pos[i],d*(1/l),l,nullptr,true,true))continue;a.from[a.n]=m;a.w[a.n++]=1/l;w+=1/l;best=std::max(best,old[m]);}
        if(w>0){for(int k=0;k<a.n;k++)a.w[k]/=w;seenBy[i]=best*.5f;
            #pragma omp critical
            fix.push_back(a);} } }
    say("places looked at from the pitch and the stands"); const float Half=1/16.f;      // half floats end at 65,504
    LampHave.resize((size_t)n*2);Have.resize((size_t)n*2);
    int bad=0; for(int group=5;group<ac;group++){
        // quick: the same light in a fraction of the time, to look at until the full one is there. From fewer directions, and off the grass only at every second
        // place each way. The ones between take the light of those next to them, but only of what they can see, or the sky above a roof would shine through it.
        const char*list=av[group]; const bool quick=!strncmp(list,"quick:",6); if(quick)list+=6; if(!quick)omp_set_num_threads(threads); const int rays=quick?QuickRays:144; HD=dirs(quick?QuickBounce:64); auto D=dirs(rays); std::vector<float> Y(rays*9);for(int i=0;i<rays;i++)sh(D[i],&Y[i*9]);
        Kinds.clear();Lamps.clear(); for(const char*s=list;*s;){const char*e=strchr(s,',');if(!e)e=s+strlen(s);if(e>s){Kind k;k.name.assign(s,e);k.snow=k.name.back()=='5';Kinds.push_back(k);}s=*e?e+1:e;} K=(int)Kinds.size(); if(!K||K>MAXK)return fail("wrong number of kinds in",av[group]);
        for(int k=0;k<K;k++){if(!readKind(Kinds[k],Lamps,k,id))return fail("cannot read the kind",Kinds[k].name);if(memcmp(&Kinds[k].toSun,&Kinds[0].toSun,sizeof(V)))return fail("another sun in",Kinds[k].name);Kinds[k].rayFar.resize(rays);for(int r=0;r<rays;r++)Kinds[k].rayFar[r]=sky(Kinds[k],D[r]);Kinds[k].rayNear.resize(HD.size());for(size_t r=0;r<HD.size();r++)Kinds[k].rayNear[r]=sky(Kinds[k],HD[r]);}
        standLamps();
        std::fill(LampHave.begin(),LampHave.end(),0);std::fill(Have.begin(),Have.end(),0);LampCache.assign((size_t)n*2*K,0);Cache.assign((size_t)n*2*K,0); std::vector<uint16_t> light((size_t)total*K*27);
        auto between=[&](int i){int q=pts[i];return !onGrass[i]&&((q%FX|q/FX%FY|q/FX/FY)&1);};
        struct Turf{int i;V all[MAXK],other[MAXK];}; std::vector<Turf> turf; auto upward=[](const Vox&v,int c){return std::max(0.f,.88623f*v.c[c][0]+1.02333f*v.c[c][2]+.49542f*v.c[c][6]);}; auto level=[&](const Vox&v){return V{upward(v,0),upward(v,1),upward(v,2)};};      // light on level ground
        #pragma omp parallel for schedule(dynamic,256)
        for(int i=0;i<total;i++){ if(quick&&i<nf&&between(i))continue; Vox o[MAXK];memset(o,0,sizeof(Vox)*K);V p=pos[i];
            auto in=[](float a,float b){float t=std::min(1.f,std::max(0.f,(b+500-std::fabs(a))/500));return t*t*(3-2*t);}; float grass=onGrass[i]?1+(GrassSky-1)*in(p.x,5400)*in(p.y,3550):1;
            for(int r=0;r<rays;r++){Hit h;V L[MAXK];if(!trace(p,D[r],1e6f,&h,false))for(int k=0;k<K;k++)L[k]=Kinds[k].rayFar[r]*grass;else{V m=Nrm[h.tri],a[MAXK],b[MAXK];int side=dot(m,D[r])>0;if(side)m=m*-1.f;direct(p+D[r]*h.t,m,h.tri,side,h.t,a);indirect(h.tri,side,m,b);for(int k=0;k<K;k++)L[k]=colour(h.tri,Kinds[k])*(a[k]+b[k])*(1/PI);}
                float s=4*PI/rays;for(int j=0;j<9;j++){float w=Y[r*9+j]*s;for(int k=0;k<K;k++){o[k].c[0][j]+=L[k].x*w;o[k].c[1][j]+=L[k].y*w;o[k].c[2][j]+=L[k].z*w;}}}
            for(const Lamp&l:Lamps)if(l.soft){V d;float r,s=reach(l,p,d,r),y[9];if(s*l.most<.01f||trace(p,d,r-60,nullptr,true,true))continue;sh(d,y);for(int j=0;j<9;j++)for(int k=0;k<K;k++){V a=l.power[k]*(s*y[j]);o[k].c[0][j]+=a.x;o[k].c[1][j]+=a.y;o[k].c[2][j]+=a.z;}}
            // Lamps that throw no shadows in the game: their direct light comes from here, so they need not be drawn. 0.6 is only for light that bounces.
            // Closer than 10 m a lamp gets no brighter. Hardly anything but roof steel is that close: without this limit the numbers ran over beside a lamp, and steel
            // around it turned black, or glared like a neon tube.
            static const float Closest2=1000.f*1000.f;
            // Nine numbers are too few for a lamp: level ground would get up to 8% too little from a low one. The seventh makes up for it.
            Turf t;t.i=onGrass[i]&&std::fabs(p.x)<5900&&std::fabs(p.y)<4050?i:-1;for(int k=0;k<K&&t.i>=0;k++)t.other[k]=level(o[k]);
            for(const Lamp&l:Lamps)if(l.given>0){V d;float r,s=reach(l,p,d,r),y[9];if(l.square)s*=std::min(1.f,r*r/Closest2)/.6f;if(s*l.given<.01f)continue;sh(d,y);if(d.z>0)y[6]+=std::min(1.f,d.z*10)*(d.z-(.25f+.5f*d.z+.15625f*(3*d.z*d.z-1)))/.49542f;for(int j=0;j<9;j++)for(int k=0;k<K;k++){V a=l.shown[k]*(s*y[j]);o[k].c[0][j]+=a.x;o[k].c[1][j]+=a.y;o[k].c[2][j]+=a.z;}}
            if(t.i>=0){for(int k=0;k<K;k++)t.all[k]=level(o[k]);
                #pragma omp critical
                turf.push_back(t);}
            for(int k=0;k<K;k++)for(int j=0;j<27;j++)light[((size_t)i*K+k)*27+j]=half(o[k].c[0][j]*Half); }
        LampCache=std::vector<uint32_t>();Cache=std::vector<uint32_t>(); say("light gathered for %s",av[group]);
        for(int k=0;k<K;k++){ std::vector<Vox> vox(total),old; for(int i=0;i<total;i++)for(int j=0;j<27;j++)vox[i].c[0][j]=full(light[((size_t)i*K+k)*27+j])/Half;
            if(quick)for(int axis=0;axis<3;axis++){      // along x, then y, then z: the two next to a place along the last axis on which it was left out are known by then
            #pragma omp parallel for schedule(dynamic,4096)
            for(int i=0;i<nf;i++){ if(!between(i))continue; int q=pts[i],x=q%FX,y=q/FX%FY,z=q/FX/FY; if((z&1?2:y&1?1:0)!=axis)continue; Vox a;memset(&a,0,sizeof a);float w=0; const bool open=link[i]>>(axis*2)&3;
                for(int c=0;c<2;c++){int d=1-2*c,g=idx[((size_t)(z+(axis==2)*d)*FY+y+(axis==1)*d)*FX+x+(axis==0)*d];if(g<0||onGrass[g]||(open&&!(link[i]>>(axis*2+c)&1)))continue;/* the grass sees more sky, see GrassSky */
                    float b=open?1:seenBy[g]+.05f;w+=b;for(int j=0;j<27;j++)a.c[0][j]+=vox[g].c[0][j]*b;}
                if(w>0)for(int j=0;j<27;j++)vox[i].c[0][j]=a.c[0][j]/w; } }
            for(int round=0;round<3;round++){ old=vox;
            #pragma omp parallel for schedule(dynamic,4096)
            for(int i=0;i<nf;i++){ if(!link[i])continue; int q=pts[i],x=q%FX,y=q/FX%FY,z=q/FX/FY; Vox a=old[i];float w=1; for(int d=0;d<6;d++)if(link[i]>>d&1){int g=idx[((size_t)(z+(d==4)-(d==5))*FY+y+(d==2)-(d==3))*FX+x+(d==0)-(d==1)];w+=1;for(int j=0;j<27;j++)a.c[0][j]+=old[g].c[0][j];} for(int j=0;j<27;j++)vox[i].c[0][j]=a.c[0][j]/w; } }
            // Blades shade each other from the sky (Blades is their mean shading) but not from a lamp. The grass gets one number for all places and colours, the share
            // of the lamps on the pitch, and shades that much less. The rest is made up for here, or shaded grass turns blue and the corners get too bright.
            // Less shaded blades also mirror more of the sky (Mirror, blue only): half of it is taken back, all of it would turn the white lines yellow.
            double sum=0,rest=0; for(const Turf&t:turf)if(std::fabs(pos[t.i].x)<5250&&std::fabs(pos[t.i].y)<3400){sum+=t.all[k].y;rest+=t.other[k].y;} const float share=sum>0?(float)std::max(0.,1-rest/sum):0,Blades=.6f,Mirror[3]={0,0,.35f};
            if(share>0)for(const Turf&t:turf){V p=pos[t.i];float w=std::min(1.f,std::max(0.f,(5900-std::fabs(p.x))/400))*std::min(1.f,std::max(0.f,(4050-std::fabs(p.y))/400));
                const float all[3]={t.all[k].x,t.all[k].y,t.all[k].z},other[3]={t.other[k].x,t.other[k].y,t.other[k].z};
                for(int c=0;c<3;c++)if(all[c]>0){float want=(all[c]-(1-Blades)*(1+Mirror[c]*share)*other[c])/(all[c]*(Blades+(1-Blades)*share)),s=1+w*(std::min(1.5f,std::max(.5f,want))-1);for(int j=0;j<9;j++)vox[t.i].c[c][j]*=s;} }
            for(auto&fix:fixes){ old=vox; for(const Fix&f:fix){Vox a;memset(&a,0,sizeof a);for(int s=0;s<f.n;s++)for(int j=0;j<27;j++)a.c[0][j]+=old[f.from[s]].c[0][j]*f.w[s];vox[f.at]=a;} } old=std::vector<Vox>();
    int bricks=(int)fine.size()+CX*CY*CZ; int bx=std::min(bricks,256),r1=(bricks+bx-1)/bx,by=std::min(r1,256),bz=(r1+by-1)/by; int DX=bx*5,DY=by*5,DZ=bz*5; size_t cells=(size_t)DX*DY*DZ;
    std::vector<uint32_t> amb(cells); std::vector<uint8_t> co[6],bent(cells*4,128),dl(cells,255),ind((size_t)IX*IY*IZ*4); for(auto&k:co)k.assign(cells*4,128);
    auto pf=[](float x,int mb){ if(!(x>0))return 0u; int e;float m=std::frexp(x,&e); e+=14; if(e<=0)return 0u; if(e>30)return (30u<<mb)|((1u<<mb)-1); uint32_t k=(uint32_t)((m*2-1)*(1<<mb)+.5f); if(k>>mb){k=0;e++;} return ((uint32_t)e<<mb)|k; };
    const float den[8]={.488603f/.282095f,.488603f/.282095f,.488603f/.282095f,1.092548f/.282095f,1.092548f/.282095f,4*.315392f/.282095f,1.092548f/.282095f,2*.546274f/.282095f};
    auto put=[&](int b,int k,const Vox&o){ size_t q=((size_t)(b/bx/by*5+k/25)*DY+(b/bx%by*5+k/5%5))*DX+b%bx*5+k%5; amb[q]=pf(o.c[0][0],6)|pf(o.c[1][0],6)<<11|pf(o.c[2][0],5)<<22;
        for(int c=0;c<3;c++)for(int j=0;j<8;j++){float a=o.c[c][0]>1e-6f?o.c[c][j+1]/o.c[c][0]/den[j]:0;co[c*2+j/4][q*4+j%4]=(uint8_t)std::min(255.f,std::max(0.f,(a*.5f+.5f)*255+.5f));} };
    int b=0; for(int z=0;z<CZ;z++)for(int y=0;y<CY;y++)for(int x=0;x<CX;x++,b++){ for(int k=0;k<125;k++)put(b,k,vox[nf+((z*4+k/25)*GY+y*4+k/5%5)*GX+x*4+k%5]); for(int s=0;s<64;s++){size_t q=((size_t)(z*4+s/16)*IY+y*4+s/4%4)*IX+x*4+s%4;uint8_t e[4]={(uint8_t)(b%bx),(uint8_t)(b/bx%by),(uint8_t)(b/bx/by),4};memcpy(&ind[q*4],e,4);} }
    for(int g:fine){int x=g%IX*4,y=g/IX%IY*4,z=g/IX/IY*4;for(int k=0;k<125;k++)put(b,k,vox[idx[((z+k/25)*FY+y+k/5%5)*FX+x+k%5]]);uint8_t e[4]={(uint8_t)(b%bx),(uint8_t)(b/bx%by),(uint8_t)(b/bx/by),1};memcpy(&ind[g*4],e,4);b++;}
            const std::string name=Folder+"/"+id+"_"+Kinds[k].name,to=name+(quick?".rough":".bin"),tmp=to+".tmp"; FILE*f=fopen(tmp.c_str(),"wb"); if(!f)return fail("cannot write",tmp);
            int32_t hd[8]={0x344D4C46,IX,IY,IZ,DX,DY,DZ,bricks}; float bd[6]={O.x,O.y,O.z,O.x+CX*1600.f,O.y+CY*1600.f,O.z+CZ*1600.f}; fwrite(hd,4,8,f);fwrite(bd,4,6,f);V ts=Kinds[k].sun.x>0?Kinds[k].toSun:V{0,0,0};fwrite(&ts,4,3,f);fwrite(ind.data(),1,ind.size(),f);fwrite(amb.data(),4,cells,f);for(auto&k:co)fwrite(k.data(),1,k.size(),f);fwrite(bent.data(),1,bent.size(),f);fwrite(dl.data(),1,dl.size(),f);
            if(share>0){fwrite(&share,4,1,f);say("%.2f of the light on the pitch from lamps",share);}
            bool ok=!ferror(f); ok=!fclose(f)&&ok; if(ok&&!quick)shrink(tmp); if(!ok||!MoveFileExA(tmp.c_str(),to.c_str(),MOVEFILE_REPLACE_EXISTING)){DeleteFileA(tmp.c_str());bad=fail("cannot write",to);continue;} if(!quick)DeleteFileA((name+".rough").c_str());
            say("done: %s%s, %d bricks, %.1f MB",quick?"rough ":"",Kinds[k].name.c_str(),bricks,(cells*33+ind.size())/1048576.); } }
    tidy(id); say("finished"); return bad; }
