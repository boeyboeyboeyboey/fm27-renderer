// Stored light for one stadium: sky and bounce light per place and direction, packed for UE5's volumetric lightmap.
//   bake <stadium.soup> <x.light> <out.bin> <rays> <x.sky> <stadium.crowd>      (built and run by bake_stadium.py)
#include <vector>
#include <cstdio>
#include <cstdint>
#include <cmath>
#include <cstring>
#include <cstdlib>
#include <algorithm>
#include <chrono>
#include <omp.h>
#include <intrin.h>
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
    for(;;){ const Node&n=N[c]; if(n.n){ for(int i=n.first;i<n.first+n.n;i++){if(solid&&Person[i])continue;const Tri&k=T[i];V p=cross(d,k.e2);float det=dot(k.e1,p);if(std::fabs(det)<1e-9f)continue;float f=1/det;V s=o-k.a;float u=dot(s,p)*f;if(u<0||u>1)continue;V q=cross(s,k.e1);float v=dot(d,q)*f;if(v<0||u+v>1)continue;float r=dot(k.e2,q)*f;if(r>.5f&&r<t){t=r;hit=i;if(any)return true;}} if(!sp)break;c=st[--sp]; }
        else{ float a=box(N[n.first]),b=box(N[n.first+1]); int x=n.first,y=n.first+1; if(a>b){std::swap(a,b);std::swap(x,y);} if(a>1e29f){if(!sp)break;c=st[--sp];}else{if(b<1e29f)st[sp++]=y;c=x;} } }
    if(hit<0)return false; if(h){h->t=t;h->tri=hit;} return true; }
static void sh(V d,float*y){ y[0]=.282095f;y[1]=-.488603f*d.y;y[2]=.488603f*d.z;y[3]=-.488603f*d.x;y[4]=1.092548f*d.x*d.y;y[5]=-1.092548f*d.y*d.z;y[6]=.315392f*(3*d.z*d.z-1);y[7]=-1.092548f*d.x*d.z;y[8]=.546274f*(d.x*d.x-d.y*d.y); }
static V SunDir,SunE; static const float PI=3.14159265f;
struct Lamp{V at,aim;float radius,cosIn,cosOut;V power;int square;float fade;int shadow,ies;}; static std::vector<Lamp> Lamps;
static float beam(float c){ static const float K[19]={1,.995f,.985f,.97f,.95f,.925f,.895f,.86f,.815f,.76f,.695f,.615f,.52f,.41f,.28f,.14f,.04f,.005f,0}; float a=std::acos(std::min(1.f,std::max(-1.f,c)))*57.29578f/5; if(a>=18)return 0; int i=(int)a; return K[i]+(K[i+1]-K[i])*(a-i); }
static V lamps(V p,V n){ V e{0,0,0}; for(const Lamp&l:Lamps){ V d=l.at-p; float q=dot(d,d),r=std::sqrt(q); if(r>=l.radius)continue; d=d*(1/r); float c=dot(n,d); if(c<=0)continue; float a=-dot(d,l.aim),s=std::min(1.f,std::max(0.f,(a-l.cosOut)/(l.cosIn-l.cosOut))); if(s<=0)continue; s*=s*c; float w=q/(l.radius*l.radius);
        if(l.square){w=1-w*w;s*=w*w*1e4f/q*.6f;/* set against the ray-traced night */}else s*=std::pow(1-w,l.fade); if(l.ies)s*=beam(a); if(s*std::max(l.power.x,l.power.z)<.01f)continue; if(l.shadow&&trace(p+n*1.5f,d,r-60,nullptr,true))continue; e=e+l.power*s; } return e; }
static std::vector<V> SkyPic; static float SkyGain=1, BounceGain=1; static int StadiumTris;
// Set against the ray-traced look, which bounces more and less green light than the real surfaces (grass .06 .10 .03, crowd .14 .11 .10)
// and lets the grass see about twice as much sky as the roof leaves open.
static V GrassBounce{.18f,.17f,.13f}, CrowdBounce{.36f,.27f,.22f}; static float GrassSky=1.8f;
static V sky(V d){ if(!SkyPic.empty()){ if(d.z<-.02f)return{0,0,0}; float x=std::fabs(d.x),y=std::fabs(d.y),z=std::fabs(d.z);int f;float u,v,m; if(x>=y&&x>=z){m=x;f=d.x>0?0:1;u=d.x>0?-d.z:d.z;v=-d.y;}else if(y>=z){m=y;f=d.y>0?2:3;u=d.x;v=d.y>0?d.z:-d.z;}else{m=z;f=d.z>0?4:5;u=d.z>0?d.x:-d.x;v=-d.y;}
        int i=std::min(15,(int)((u/m*.5f+.5f)*16)),j=std::min(15,(int)((v/m*.5f+.5f)*16)); return SkyPic[f*256+j*16+i]*SkyGain; }
    return{0,0,0}; }
static std::vector<V> dirs(int n){ std::vector<V> r(n);for(int i=0;i<n;i++){float z=1-(2*i+1.f)/n,a=i*2.39996323f,s=std::sqrt(1-z*z);r[i]={s*std::cos(a),s*std::sin(a),z};}return r; }
static std::vector<V> LampCache; static std::vector<uint8_t> LampHave;
static V direct(V p,V n,int tri,int side){ V e{0,0,0}; float c=dot(n,SunDir); if(SunE.x>0&&c>0&&!trace(p+n*1.5f,SunDir,1e6f,nullptr,true))e=SunE*c;
    size_t k=(size_t)tri*2+side; if(!LampHave[k]){LampCache[k]=lamps(T[tri].a+(T[tri].e1+T[tri].e2)*(1/3.f),n);_ReadWriteBarrier();LampHave[k]=1;} return (e+LampCache[k])*BounceGain; }
static std::vector<V> Cache; static std::vector<uint8_t> Have; static std::vector<V> HD;
static V indirect(int tri,int side,V n){ size_t k=tri*2+side; if(Have[k])return Cache[k]; V p=T[tri].a+(T[tri].e1+T[tri].e2)*(1/3.f)+n*2.f; V e{0,0,0}; float w=0;
    for(V d:HD){float c=dot(d,n);if(c<=0)continue;w+=c;Hit h;if(!trace(p,d,1e6f,&h,false))e=e+sky(d)*c;else{V m=Nrm[h.tri];int z=dot(m,d)>0;if(z)m=m*-1.f;e=e+Col[h.tri]*direct(p+d*h.t,m,h.tri,z)*(c/PI);}}
    e=e*(w>0?PI/w:0); Cache[k]=e; _ReadWriteBarrier(); Have[k]=1; return e; }
struct Vox{ float c[3][9]; float seen; };
int main(int ac,char**av){ auto t0=std::chrono::steady_clock::now(); auto sec=[&]{return std::chrono::duration<double>(std::chrono::steady_clock::now()-t0).count();};
    int rays=ac>4?atoi(av[4]):144; FILE*f=fopen(av[1],"rb"); int n; fread(&n,4,1,f); std::vector<V> v(n*3),c(n); fread(v.data(),12,n*3,f); fread(c.data(),12,n,f); fclose(f); StadiumTris=n;
    if(const char*g=getenv("GRASS"))sscanf(g,"%f,%f,%f,%f",&GrassBounce.x,&GrassBounce.y,&GrassBounce.z,&GrassSky); if(const char*g=getenv("CROWD"))sscanf(g,"%f,%f,%f",&CrowdBounce.x,&CrowdBounce.y,&CrowdBounce.z); c[n-1]=c[n-2]=GrassBounce;
    {std::vector<V> w;std::vector<V> k;w.reserve(v.size());for(int i=0;i<n;i++){struct P{V a,b,c;};std::vector<P> st{{v[i*3],v[i*3+1],v[i*3+2]}};while(!st.empty()){P t=st.back();st.pop_back();V ab=t.b-t.a,bc=t.c-t.b,ca=t.a-t.c;float x=dot(ab,ab),y=dot(bc,bc),z=dot(ca,ca),m=std::max({x,y,z});if(m<=600.f*600.f||!(m<1e12f)){w.push_back(t.a);w.push_back(t.b);w.push_back(t.c);k.push_back(c[i]);continue;}if(m==x){V h=(t.a+t.b)*.5f;st.push_back({t.a,h,t.c});st.push_back({h,t.b,t.c});}else if(m==y){V h=(t.b+t.c)*.5f;st.push_back({t.a,t.b,h});st.push_back({t.a,h,t.c});}else{V h=(t.c+t.a)*.5f;st.push_back({t.a,t.b,h});st.push_back({h,t.b,t.c});}}}
        printf("%d -> %d triangles\n",n,(int)k.size());v.swap(w);c.swap(k);StadiumTris=n=(int)c.size();}
    if(const char*g=getenv("SKY_GAIN"))SkyGain=(float)atof(g); if(const char*g=getenv("BOUNCE_GAIN"))BounceGain=(float)atof(g);
    if(ac>5&&(f=fopen(av[5],"rb"))){SkyPic.resize(1536);fread(SkyPic.data(),12,1536,f);fclose(f);}
    if(ac>6&&(f=fopen(av[6],"rb"))){V k[8];static const int F[12][3]={{0,1,3},{0,3,2},{4,7,5},{4,6,7},{0,5,1},{0,4,5},{2,3,7},{2,7,6},{0,2,6},{0,6,4},{1,5,7},{1,7,3}}; int people=0;
        while(fread(k,12,8,f)==8){V m{0,0,0};for(V q:k)m=m+q*.125f;V up=(k[4]-k[0]);for(int i=0;i<8;i++){V q=k[i]-m;float a=dot(q,up)/dot(up,up);V side=q-up*a;q=m+up*(i<4?-.42f:.46f)+side*.7f;k[i]=q;}
            for(auto&t:F){for(int j:t)v.push_back(k[j]);c.push_back(CrowdBounce);}people++;} fclose(f);n=(int)c.size();printf("%d people\n",people);}
    f=fopen(av[2],"r"); fscanf(f,"%f %f %f %f %f %f",&SunDir.x,&SunDir.y,&SunDir.z,&SunE.x,&SunE.y,&SunE.z); {Lamp l; while(fscanf(f,"%f %f %f %f %f %f %f %f %f %f %f %f %d %f %d %d",&l.at.x,&l.at.y,&l.at.z,&l.aim.x,&l.aim.y,&l.aim.z,&l.radius,&l.cosIn,&l.cosOut,&l.power.x,&l.power.y,&l.power.z,&l.square,&l.fade,&l.shadow,&l.ies)==16)Lamps.push_back(l);} fclose(f); printf("%d lamps\n",(int)Lamps.size()); SunDir=norm(SunDir);
    std::vector<V> lo(n),hi(n);std::vector<int> id(n);for(int i=0;i<n;i++){id[i]=i;V a=v[i*3],b=v[i*3+1],d=v[i*3+2];lo[i]={std::min({a.x,b.x,d.x}),std::min({a.y,b.y,d.y}),std::min({a.z,b.z,d.z})};hi[i]={std::max({a.x,b.x,d.x}),std::max({a.y,b.y,d.y}),std::max({a.z,b.z,d.z})};}
    build(lo,hi,id); T.resize(n);Col.resize(n);Nrm.resize(n);Person.resize(n);for(int i=0;i<n;i++){int k=id[i];Person[i]=k>=StadiumTris;T[i]={v[k*3],v[k*3+1]-v[k*3],v[k*3+2]-v[k*3]};Col[i]=c[k];Nrm[i]=norm(cross(T[i].e1,T[i].e2));}
    printf("%.1f s tree built, %d triangles\n",sec(),n);
    // Two sizes of brick: 4 m with a value every metre around what can be seen, 16 m with a value every 4 m elsewhere. One layer of values lies 5 cm above the grass.
    const float hF=100; const int CX=17,CY=13,CZ=5; const V O{-13600,-10400,-1595}; const int IX=CX*4,IY=CY*4,IZ=CZ*4;
    std::vector<uint8_t> mark(IX*IY*IZ); auto B=[&](V p,int*q){q[0]=(int)std::floor((p.x-O.x)/400);q[1]=(int)std::floor((p.y-O.y)/400);q[2]=(int)std::floor((p.z-O.z)/400);return q[0]>=0&&q[1]>=0&&q[2]>=0&&q[0]<IX&&q[1]<IY&&q[2]<IZ;};
    for(int i=0;i<n;i++){ const Tri&t=T[i]; if(id[i]<StadiumTris&&std::fabs(t.a.z)<1&&std::fabs(t.a.z+t.e1.z)<1&&std::fabs(t.a.z+t.e2.z)<1)continue; float L=std::max({std::sqrt(dot(t.e1,t.e1)),std::sqrt(dot(t.e2,t.e2)),std::sqrt(dot(t.e2-t.e1,t.e2-t.e1))}); int k=(int)(L/90)+1;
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
    int nf=(int)pts.size(), total=nf+GX*GY*GZ; std::vector<Vox> vox(total); std::vector<V> pos(total);
    for(int i=0;i<nf;i++){int q=pts[i];pos[i]={O.x+(q%FX)*hF,O.y+(q/FX%FY)*hF,O.z+(q/FX/FY)*hF};} for(int i=0;i<total-nf;i++)pos[nf+i]={O.x+(i%GX)*400.f,O.y+(i/GX%GY)*400.f,O.z+(i/GX/GY)*400.f};
    printf("%.1f s bricks: %d of %d fine kept, %d places\n",sec(),(int)fine.size(),all,total);
    Cache.resize(n*2);LampCache.resize(n*2);LampHave.assign(n*2,0);Have.assign(n*2,0);HD=dirs(64); auto D=dirs(rays); std::vector<float> Y(rays*9);for(int i=0;i<rays;i++)sh(D[i],&Y[i*9]);
    #pragma omp parallel for schedule(dynamic,256)
    for(int i=0;i<total;i++){ Vox&o=vox[i];memset(&o,0,sizeof o);V p=pos[i]; int own=count(p);
        // On a surface: step to the side people see.
        for(int k=0;k<13;k++){static const float A[13][3]={{1,0,0},{0,1,0},{0,0,1},{.7f,.7f,0},{.7f,-.7f,0},{.7f,0,.7f},{.7f,0,-.7f},{0,.7f,.7f},{0,.7f,-.7f},{.6f,.6f,.6f},{.6f,.6f,-.6f},{.6f,-.6f,.6f},{-.6f,.6f,.6f}};V d{A[k][0],A[k][1],A[k][2]};Hit h;
            if(std::fabs(p.z-5)>1&&trace(p-d*8,d,16,&h,false,true)){V m=Nrm[h.tri],s=p-d*8+d*h.t,a=s+m*15,b=s-m*15;int ca=count(a),cb=count(b);p=ca>=cb?a:b;own=std::max(ca,cb);pos[i]=p;break;}}
        o.seen=(float)own;
        auto in=[](float a,float b){float t=std::min(1.f,std::max(0.f,(b+500-std::fabs(a))/500));return t*t*(3-2*t);}; float grass=std::fabs(p.z-5)<1?1+(GrassSky-1)*in(p.x,5400)*in(p.y,3550):1;
        for(int r=0;r<rays;r++){Hit h;V L;if(!trace(p,D[r],1e6f,&h,false))L=sky(D[r])*grass;else{V m=Nrm[h.tri];int side=dot(m,D[r])>0;if(side)m=m*-1.f;L=Col[h.tri]*(direct(p+D[r]*h.t,m,h.tri,side)+indirect(h.tri,side,m))*(1/PI);}
            float s=4*PI/rays;for(int k=0;k<9;k++){float w=Y[r*9+k]*s;o.c[0][k]+=L.x*w;o.c[1][k]+=L.y*w;o.c[2][k]+=L.z*w;}} }
    printf("%.1f s light gathered\n",sec());
    // Even out the rays' noise between places that see each other, away from the crowd and not across the grass layer.
    { std::vector<uint8_t> people(idx.size()); for(int i=0;i<n;i++)if(Person[i]){V p=T[i].a;int x=(int)std::lround((p.x-O.x)/hF),y=(int)std::lround((p.y-O.y)/hF),z=(int)std::lround((p.z-O.z)/hF);for(int k=0;k<27;k++){int a=x+k%3-1,b=y+k/3%3-1,c=z+k/9-1;if(a>=0&&b>=0&&c>=0&&a<FX&&b<FY&&c<FZ)people[((size_t)c*FY+b)*FX+a]=1;}}
    for(int round=0;round<3;round++){ std::vector<Vox> old=vox;
    #pragma omp parallel for schedule(dynamic,1024)
    for(int i=0;i<nf;i++){ int q=pts[i],x=q%FX,y=q/FX%FY,z=q/FX/FY; if(people[q])continue; Vox a=old[i];float w=1;
        for(int k=0;k<6;k++){int nx=x+(k==0)-(k==1),ny=y+(k==2)-(k==3),nz=z+(k==4)-(k==5);if(nx<0||ny<0||nz<0||nx>=FX||ny>=FY||nz>=FZ)continue;int g=idx[((size_t)nz*FY+ny)*FX+nx];if(g<0||(k>3&&(std::fabs(pos[i].z-5)<1||std::fabs(pos[g].z-5)<1)))continue;V d=pos[g]-pos[i];float l=std::sqrt(dot(d,d));if(trace(pos[i],d*(1/l),l,nullptr,true))continue;w+=1;for(int c=0;c<3;c++)for(int j=0;j<9;j++)a.c[c][j]+=old[g].c[c][j];}
        for(int c=0;c<3;c++)for(int j=0;j<9;j++)vox[i].c[c][j]=a.c[c][j]/w; } } }
    // A place behind a wall, under a step or on top of a thin roof would spoil the side people see: it takes the light of the
    // places next to it that are seen from far more viewpoints, if something solid lies between.
    int fixed=0; for(int round=0;round<2;round++){ std::vector<Vox> old=vox;
    #pragma omp parallel for schedule(dynamic,1024) reduction(+:fixed)
    for(int i=0;i<total;i++){ float own=old[i].seen; if(own>12)continue; bool co=i>=nf; int q=co?i-nf:pts[i],X=co?GX:FX,YY=co?GY:FY,Z=co?GZ:FZ,x=q%X,y=q/X%YY,z=q/X/YY; Vox a;memset(&a,0,sizeof a);float w=0,best=0;
        for(int k=0;k<27;k++){int nx=x+k%3-1,ny=y+k/3%3-1,nz=z+k/9-1;if(nx<0||ny<0||nz<0||nx>=X||ny>=YY||nz>=Z)continue;int m=(nz*YY+ny)*X+nx;m=co?nf+m:idx[m];if(m<0||m==i||old[m].seen<own*2+2)continue;V d=pos[m]-pos[i];float l=std::sqrt(dot(d,d));if(!trace(pos[i],d*(1/l),l,nullptr,true,true))continue;float s=1/l;w+=s;best=std::max(best,old[m].seen);for(int c=0;c<3;c++)for(int j=0;j<9;j++)a.c[c][j]+=old[m].c[c][j]*s;}
        if(w>0){for(int c=0;c<3;c++)for(int j=0;j<9;j++)vox[i].c[c][j]=a.c[c][j]/w;vox[i].seen=best*.5f;fixed++;} } }
    // pack
    int bricks=(int)fine.size()+CX*CY*CZ; int bx=std::min(bricks,256),r1=(bricks+bx-1)/bx,by=std::min(r1,256),bz=(r1+by-1)/by; int DX=bx*5,DY=by*5,DZ=bz*5; size_t cells=(size_t)DX*DY*DZ;
    std::vector<uint32_t> amb(cells); std::vector<uint8_t> co[6],bent(cells*4,128),dl(cells,255),ind((size_t)IX*IY*IZ*4); for(auto&k:co)k.assign(cells*4,128);
    auto pf=[](float x,int mb){ if(!(x>0))return 0u; int e;float m=std::frexp(x,&e); e+=14; if(e<=0)return 0u; if(e>30)return (30u<<mb)|((1u<<mb)-1); uint32_t k=(uint32_t)((m*2-1)*(1<<mb)+.5f); if(k>>mb){k=0;e++;} return ((uint32_t)e<<mb)|k; };
    const float den[8]={.488603f/.282095f,.488603f/.282095f,.488603f/.282095f,1.092548f/.282095f,1.092548f/.282095f,4*.315392f/.282095f,1.092548f/.282095f,2*.546274f/.282095f};
    auto put=[&](int b,int k,const Vox&o){ size_t q=((size_t)(b/bx/by*5+k/25)*DY+(b/bx%by*5+k/5%5))*DX+b%bx*5+k%5; amb[q]=pf(o.c[0][0],6)|pf(o.c[1][0],6)<<11|pf(o.c[2][0],5)<<22;
        for(int c=0;c<3;c++)for(int j=0;j<8;j++){float a=o.c[c][0]>1e-6f?o.c[c][j+1]/o.c[c][0]/den[j]:0;co[c*2+j/4][q*4+j%4]=(uint8_t)std::min(255.f,std::max(0.f,(a*.5f+.5f)*255+.5f));} };
    int b=0; for(int z=0;z<CZ;z++)for(int y=0;y<CY;y++)for(int x=0;x<CX;x++,b++){ for(int k=0;k<125;k++)put(b,k,vox[nf+((z*4+k/25)*GY+y*4+k/5%5)*GX+x*4+k%5]); for(int s=0;s<64;s++){size_t q=((size_t)(z*4+s/16)*IY+y*4+s/4%4)*IX+x*4+s%4;uint8_t e[4]={(uint8_t)(b%bx),(uint8_t)(b/bx%by),(uint8_t)(b/bx/by),4};memcpy(&ind[q*4],e,4);} }
    for(int g:fine){int x=g%IX*4,y=g/IX%IY*4,z=g/IX/IY*4;for(int k=0;k<125;k++)put(b,k,vox[idx[((z+k/25)*FY+y+k/5%5)*FX+x+k%5]]);uint8_t e[4]={(uint8_t)(b%bx),(uint8_t)(b/bx%by),(uint8_t)(b/bx/by),1};memcpy(&ind[g*4],e,4);b++;}
    f=fopen(av[3],"wb"); int32_t hd[8]={0x334D4C46,IX,IY,IZ,DX,DY,DZ,bricks}; float bd[6]={O.x,O.y,O.z,O.x+CX*1600.f,O.y+CY*1600.f,O.z+CZ*1600.f}; fwrite(hd,4,8,f);fwrite(bd,4,6,f);V ts=SunE.x>0?SunDir:V{0,0,0};fwrite(&ts,4,3,f);fwrite(ind.data(),1,ind.size(),f);fwrite(amb.data(),4,cells,f);for(auto&k:co)fwrite(k.data(),1,k.size(),f);fwrite(bent.data(),1,bent.size(),f);fwrite(dl.data(),1,dl.size(),f);fclose(f);
    printf("%.1f s done: %d bricks, %.1f MB, %d places taken from the seen side\n",sec(),bricks,(cells*33+ind.size())/1048576.,fixed);
    // light on a flat surface facing up at a few places (lux)
    auto up=[&](const Vox&o,V nn){float y[9];sh(nn,y);float A[9]={PI,2*PI/3,2*PI/3,2*PI/3,PI/4,PI/4,PI/4,PI/4,PI/4};V r{0,0,0};for(int k=0;k<9;k++)r=r+V{o.c[0][k],o.c[1][k],o.c[2][k]}*(y[k]*A[k]);return r;};
    auto near=[&](V p){int k=nf+((int)std::lround((p.z-O.z)/400)*GY+(int)std::lround((p.y-O.y)/400))*GX+(int)std::lround((p.x-O.x)/400);return k;};
    for(V p:{V{0,0,5},V{0,3000,5},V{4800,0,5},V{0,5200,805},V{0,6800,2005}}){V a=up(vox[near(p)],{0,0,1}),q=up(vox[near(p)],{0,-1,0});printf("  at %6.0f %6.0f %5.0f  up %7.0f %7.0f %7.0f   towards the pitch %7.0f %7.0f %7.0f\n",p.x,p.y,p.z,a.x,a.y,a.z,q.x,q.y,q.z);}
    return 0; }
