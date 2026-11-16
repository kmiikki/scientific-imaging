
/* Experimental Full storage v1. EXP-3.2 c6e3816430 port.
 * No capture, publication, recovery, production-v2 interpretation or remux.
 * Same-host little-endian v3 input/output; FFmpeg 8.1.2 only. */
#define _FILE_OFFSET_BITS 64
#include <libavcodec/avcodec.h>
#include <libavformat/avformat.h>
#include <libavutil/avutil.h>
#include <libavutil/sha.h>
#include <libavutil/crc.h>
#include <libavutil/intreadwrite.h>
#include <signal.h>
#include <stdatomic.h>
#include <stdarg.h>
#include <libavutil/opt.h>
#include <libavutil/imgutils.h>
#include <libavutil/pixdesc.h>
#include <libswscale/swscale.h>
#include <stdio.h>
#include <stdlib.h>
#include <stdint.h>
#include <inttypes.h>
#include <string.h>
#include <unistd.h>
#include <fcntl.h>
#include <errno.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <time.h>
#include <poll.h>
#include <sys/statvfs.h>
static atomic_uint_fast64_t log_errors=0;
static void log_callback(void *ptr,int level,const char *fmt,va_list args) {
 if(level>av_log_get_level())return;
 if(level<=AV_LOG_ERROR)atomic_fetch_add(&log_errors,1);
 av_log_default_callback(ptr,level,fmt,args);
}
static long vmhwm(void);
typedef struct {int32_t f[20];int64_t origin;} Info;
typedef struct {uint64_t index;int64_t pts,dts,duration;uint32_t size,flags,semantics,sidecount;} Frame;
_Static_assert(sizeof(Info)==88,"info");_Static_assert(sizeof(Frame)==48,"frame");
#define MAGIC 0x33505845
#define MAXPAY (32*1024*1024)
static void die(const char *s){fprintf(stderr,"STORAGE_ERROR %s\n",s);exit(2);}
static void ck(int n,const char*s){if(n<0){char b[256];av_strerror(n,b,sizeof b);fprintf(stderr,"STORAGE_ERROR %s: %s\n",s,b);exit(2);}}
static FILE *newfile(const char *s){FILE*f=fopen(s,"wx");if(!f)die("no-clobber log create");return f;}
static void hash(const uint8_t*p,size_t n,char b[65]){struct AVSHA*s=av_sha_alloc();uint8_t d[32];if(!s)die("sha alloc");av_sha_init(s,256);av_sha_update(s,p,n);av_sha_final(s,d);av_free(s);for(int i=0;i<32;i++)sprintf(b+2*i,"%02x",d[i]);b[64]=0;}
static int ioexact(FILE *f, void *p, size_t n, int eof_ok) {
 size_t done=0;
 while(done<n) {
  size_t r=fread((uint8_t*)p+done,1,n-done,f);
  if(r){done+=r;continue;}
  if(ferror(f)&&errno==EINTR){clearerr(f);continue;}
  if(!done&&feof(f)&&eof_ok)return 0;
  die("TRUNCATED_PROTOCOL_OR_READ_ERROR");
 }
 return 1;
}
static void fileput(FILE *f,const void *p,size_t n) {
 size_t done=0;
 while(done<n){size_t r=fwrite((const uint8_t*)p+done,1,n-done,f);if(!r)die("WRITE_ERROR");done+=r;}
}
static void flush(FILE *f){if(fflush(f)||ferror(f))die("FLUSH_ERROR");}
static void fileclose(FILE *f){flush(f);if(fclose(f))die("CLOSE_ERROR");}
static void put(const void *p,size_t n){fileput(stdout,p,n);}
static void stream_profile(Info *i,int source) {
 if(i->f[0]!=MAGIC||i->f[1]!=3)die("PROTOCOL_MAGIC_OR_VERSION_MISMATCH");
 if(i->f[18]||i->f[19]<0||i->f[19]>60000||i->f[3]<1||i->f[4]<1||i->f[3]>4096||i->f[4]>4096||
    i->f[13]<=0||i->f[14]<=0||i->f[15]<=0||i->f[16]<=0||i->f[11]<0||i->f[12]<=0||
    (i->f[2]!=AV_CODEC_ID_FFV1&&(!source||i->f[2]!=AV_CODEC_ID_MJPEG)))die("UNSUPPORTED_STREAM_PROFILE");
 if(i->f[2]==AV_CODEC_ID_MJPEG&&(i->f[5]!=AV_PIX_FMT_YUVJ420P&&i->f[5]!=AV_PIX_FMT_YUVJ422P&&i->f[5]!=AV_PIX_FMT_YUVJ444P))die("UNSUPPORTED_MJPEG_PIXEL_FORMAT");
 if(i->f[2]==AV_CODEC_ID_FFV1&&(i->f[5]!=AV_PIX_FMT_YUV420P&&i->f[5]!=AV_PIX_FMT_YUV422P&&i->f[5]!=AV_PIX_FMT_YUV444P))die("UNSUPPORTED_PIXEL_FORMAT");
 if(i->f[6]<0||i->f[6]>2||i->f[7]<0||i->f[7]>=AVCOL_PRI_NB||i->f[8]<0||i->f[8]>=AVCOL_TRC_NB||i->f[9]<0||i->f[9]>=AVCOL_SPC_NB||i->f[10]<0||i->f[10]>=AVCHROMA_LOC_NB)die("UNSUPPORTED_COLOR_METADATA");
 __int128 nominal=(__int128)1000000000*i->f[16]/i->f[15];
 if(nominal<=0||nominal>=((__int128)1<<56))die("UNSUPPORTED_NOMINAL_RATE");
}
static Info infoof(AVCodecParameters*c,AVRational tb,AVRational rate,int64_t origin){
 Info i={{MAGIC,3,c->codec_id,c->width,c->height,c->format,c->color_range,c->color_primaries,c->color_trc,c->color_space,c->chroma_location,c->sample_aspect_ratio.num,c->sample_aspect_ratio.den,tb.num,tb.den,rate.num,rate.den,c->profile,0,c->extradata_size},origin};return i;
}
static void paramsof(AVCodecParameters*c,Info*i,uint8_t*extra){
 c->codec_type=AVMEDIA_TYPE_VIDEO;c->codec_id=i->f[2];c->width=i->f[3];c->height=i->f[4];c->format=i->f[5];c->color_range=i->f[6];c->color_primaries=i->f[7];c->color_trc=i->f[8];c->color_space=i->f[9];c->chroma_location=i->f[10];c->sample_aspect_ratio=(AVRational){i->f[11],i->f[12]};c->profile=i->f[17];c->extradata=extra;c->extradata_size=i->f[19];
}
/* Full owner ingress: direct stream metadata and packet fields from the same
 * persistent NUT stream. No timestamp rescaling, frame synthesis or v2 upgrade. */
static void demux_v3(void) {
 AVFormatContext *in=avformat_alloc_context();AVPacket *p=av_packet_alloc();if(!in||!p)die("demux allocation");
 in->max_index_size=1024*1024;
 ck(avformat_open_input(&in,"pipe:0",NULL,NULL),"owner transport open");
 ck(avformat_find_stream_info(in,NULL),"owner stream info");
 int video=av_find_best_stream(in,AVMEDIA_TYPE_VIDEO,-1,-1,NULL,0);ck(video,"owner video stream");
 AVStream *s=in->streams[video];AVCodecParameters *c=s->codecpar;
 if(c->nb_coded_side_data)die("UNSUPPORTED_OWNER_STREAM_SIDE_DATA");
 AVRational rate=s->avg_frame_rate.num>0?s->avg_frame_rate:s->r_frame_rate;
 Info info=infoof(c,s->time_base,rate,0);stream_profile(&info,1);
 put(&info,sizeof info);put(c->extradata,c->extradata_size);flush(stdout);
 uint64_t index=0;int ret;
 while((ret=av_read_frame(in,p))>=0) {
  if(p->stream_index==video) {
   if(index>=UINT64_C(1000000000)||p->pts==AV_NOPTS_VALUE||p->dts!=p->pts||p->duration<0||p->side_data_elems||p->size<=0||p->size>MAXPAY||(p->flags&~1))die("UNSUPPORTED_OWNER_PACKET");
   Frame frame={index++,p->pts,p->dts,p->duration,p->size,p->flags,p->duration?2:0,0};
   put(&frame,sizeof frame);put(p->data,p->size);flush(stdout);
  }
  av_packet_unref(p);
 }
 if(ret!=AVERROR_EOF)ck(ret,"owner transport read");
 av_packet_free(&p);avformat_close_input(&in);
}
static void framehash(FILE*log,AVFrame*f,int ix,const char*stage){
 int n=av_image_get_buffer_size(f->format,f->width,f->height,1);ck(n,"image size");uint8_t*p=av_malloc(n);if(!p)die("image alloc");ck(av_image_copy_to_buffer(p,n,(const uint8_t*const*)f->data,f->linesize,f->format,f->width,f->height,1),"image copy");char h[65];hash(p,n,h);av_free(p);
 fprintf(log,"{\"stage\":\"%s\",\"frame_index\":%d,\"pts\":%"PRId64",\"width\":%d,\"height\":%d,\"pixel_format\":%d,\"bytes\":%d,\"sha256\":\"%s\",\"color_range\":%d,\"color_space\":%d}\n",stage,ix,f->pts,f->width,f->height,f->format,n,h,f->color_range,f->colorspace);fflush(log);
}
static const char*exact(int64_t pts,int64_t dts,int64_t dur,int n,int d,int64_t origin,int sem,int64_t*rp,int64_t*rd,int64_t*rr){
 if(n<=0||d<=0)return "INVALID_TIMEBASE";if(pts==AV_NOPTS_VALUE)return "MISSING_PTS";if(dts==AV_NOPTS_VALUE)return "MISSING_DTS";if(sem<0||sem>2)return "INVALID_DURATION_SEMANTICS";
 __int128 vals[]={(__int128)pts-origin,(__int128)dts-origin,dur},out[3];
 for(int j=0;j<3;j++){__int128 v=vals[j]*n*1000000;if(v%d)return "UNSUPPORTED_EXACT_TIMEBASE";v/=d;if(v<0&&j<2)return "UNSUPPORTED_NEGATIVE_TIMESTAMP";if(v<0)return "INVALID_DURATION";if(v>INT64_MAX/1000)return "UNSUPPORTED_TIMESTAMP_RANGE";out[j]=v;}
 if(sem==1&&dur!=0)return "INVALID_ZERO_DURATION";if(sem==0&&dur!=0)return "INVALID_UNKNOWN_DURATION";
 *rp=out[0];*rd=out[1];*rr=out[2];return "EXACT";
}
static struct AVSHA *wsha;
static uint64_t wn;
static int64_t witness_fail_after=-1,witness_written=0;
static void witness_bytes(FILE*f,const void*p,size_t n){
 if(witness_fail_after>=0&&witness_written+(int64_t)n>witness_fail_after){size_t part=witness_fail_after>witness_written?witness_fail_after-witness_written:0;if(part)fileput(f,p,part);flush(f);errno=EIO;die("WITNESS_WRITE_EIO");}
 fileput(f,p,n);witness_written+=n;av_sha_update(wsha,p,n);
}
static void witness_begin(FILE*f,Info*i,uint8_t*extra){
 uint32_t h[4]={1,56,sizeof(*i)+(uint32_t)i->f[19],15};
 wsha=av_sha_alloc();if(!wsha)die("witness sha");av_sha_init(wsha,256);wn=0;
 witness_bytes(f,"EXW32BIN",8);witness_bytes(f,h,sizeof h);witness_bytes(f,i,sizeof *i);witness_bytes(f,extra,i->f[19]);flush(f);
}
static void witness_packet(FILE*f,AVPacket*p){
 if(p->pts==AV_NOPTS_VALUE||p->dts!=p->pts||p->duration<0||p->side_data_elems||p->size<=0||p->size>MAXPAY||(p->flags&~1))die("UNSUPPORTED_ENCODER_PACKET_PROFILE");
 uint8_t digest[32];struct AVSHA*s=av_sha_alloc();if(!s)die("sha allocation");av_sha_init(s,256);av_sha_update(s,p->data,p->size);av_sha_final(s,digest);av_free(s);
 int64_t times[2]={p->pts,p->duration};uint32_t sizes[2]={p->size,p->flags};
 witness_bytes(f,times,16);witness_bytes(f,sizes,8);witness_bytes(f,digest,32);if(fflush(f))die("witness flush");wn++;
}
static void witness_end(FILE *f) {
 uint8_t h[32];av_sha_final(wsha,h);av_free(wsha);wsha=NULL;
 fileput(f,"EXW32END",8);fileput(f,&wn,8);fileput(f,h,32);fileclose(f);
}
static void frame_profile(Frame *f,Info *i,uint64_t index,int64_t *last) {
 if(f->index!=index||index>=UINT64_C(1000000000)||f->size==0||f->size>MAXPAY||f->sidecount||f->flags&~1)die("PROTOCOL_BOUNDS_OR_SEQUENCE");
 if(f->pts!=f->dts)die("UNSUPPORTED_DTS_NOT_PTS");
 if(f->semantics==1)die("UNSUPPORTED_EXPLICIT_ZERO_DURATION");
 if((f->duration==0&&f->semantics!=0)||(f->duration>0&&f->semantics!=2))die("INVALID_DURATION_SEMANTICS");
 int64_t a,b,c;const char *valid=exact(f->pts,f->dts,f->duration,i->f[13],i->f[14],i->origin,f->semantics,&a,&b,&c);
 if(strcmp(valid,"EXACT"))die(valid);
 if(a<*last)die("UNSUPPORTED_BACKWARD_PTS");
 if(c>=1000000000)die("UNSUPPORTED_LONG_PACKET_DURATION");
 if((__int128)a+c>((INT64_C(1)<<53)-1))die("UNSUPPORTED_DURATION_RANGE");
 if(index==0&&(!(f->flags&1)||a!=0))die("FIRST_PACKET_MUST_BE_ORIGIN_KEYFRAME");
 *last=a;
}
/* Direct Full-A must attest an actual supported configuration, not mistake
 * AVCodecParameters.profile=-99 for a bitstream version. Opening the pinned
 * level-3 Full encoder produces the canonical config; no pixels are encoded.
 * Reject alternate/custom slice/coder configs instead of broadening v1. */
static void full_ffv1_config(Info *i,const uint8_t *extra) {
 const AVCodec *codec=avcodec_find_encoder(AV_CODEC_ID_FFV1);AVCodecContext *probe=avcodec_alloc_context3(codec);if(!probe)die("config probe allocation");
 int same=0;
 for(int pass=0;pass<2&&!same;pass++) {
  if(pass){probe=avcodec_alloc_context3(codec);if(!probe)die("config probe allocation");}
  probe->width=i->f[3];probe->height=i->f[4];probe->pix_fmt=i->f[5];probe->level=3;probe->gop_size=pass?1:12;probe->thread_count=0;
  probe->time_base=(AVRational){i->f[13],i->f[14]};probe->framerate=(AVRational){i->f[15],i->f[16]};
  ck(avcodec_open2(probe,codec,NULL),"Full profile config probe");
  same=probe->extradata_size==i->f[19]&&!memcmp(probe->extradata,extra,i->f[19]);avcodec_free_context(&probe);
 }
 if(!same)die("UNSUPPORTED_FFV1_FULL_CONFIG");
}
static void send_packet(FILE *wit,AVPacket *p,uint64_t index) {
 witness_packet(wit,p); /* actual FFV1 output, before the source -> writer pipe */
 Frame f={index,p->pts,p->dts,p->duration,p->size,p->flags,p->duration?2:0,0};
 put(&f,sizeof f);put(p->data,p->size);flush(stdout);
}
/* Input is the explicit v3 boundary, never a feeder Matroska/NUT. A copies
 * accepted FFV1 exactly; B/C witness avcodec_receive_packet() before transport. */
static void source(int ac,char **av) {
 if(ac!=8)die("source WITNESS X Y W H ORACLE_OR_DASH");
 if(getenv("VRECORDER_WITNESS_FAIL_AFTER"))witness_fail_after=strtoll(getenv("VRECORDER_WITNESS_FAIL_AFTER"),NULL,10);
 int x=atoi(av[3]),y=atoi(av[4]),w=atoi(av[5]),h=atoi(av[6]);int crop=w||h;struct SwsContext *range_ctx=NULL;
 Info in;ioexact(stdin,&in,sizeof in,0);stream_profile(&in,1);
 if(crop&&(x<0||y<0||w<1||h<1||x>in.f[3]||y>in.f[4]||w>in.f[3]||h>in.f[4]||x+w>in.f[3]||y+h>in.f[4]||(x|y|w|h)&1))die("UNSUPPORTED_CROP_PROFILE");
 uint8_t *extra=av_mallocz(in.f[19]+AV_INPUT_BUFFER_PADDING_SIZE);if(!extra)die("alloc extra");ioexact(stdin,extra,in.f[19],0);
 if(in.f[2]==AV_CODEC_ID_FFV1&&(in.f[19]<8||av_crc(av_crc_get_table(AV_CRC_32_IEEE),0,extra,in.f[19])))die("INVALID_FFV1_CONFIG_CRC");
 if(in.f[2]==AV_CODEC_ID_FFV1)full_ffv1_config(&in,extra);
 const char *wfd=getenv("VRECORDER_WITNESS_FD");
 FILE *wit=wfd?fdopen(dup(atoi(wfd)),"wb"):newfile(av[2]);if(!wit)die("witness fd");
 FILE *oracle=strcmp(av[7],"-")?newfile(av[7]):NULL;
 int direct=in.f[2]==AV_CODEC_ID_FFV1&&!crop;Info output=in;
 AVCodecContext *dec=NULL,*enc=NULL;AVCodecParameters *par=avcodec_parameters_alloc();AVPacket *p=av_packet_alloc(),*encoded=av_packet_alloc();AVFrame *raw=av_frame_alloc();
 if(!par||!p||!encoded||!raw)die("alloc codec state");
 if(direct){witness_begin(wit,&output,extra);put(&output,sizeof output);put(extra,in.f[19]);flush(stdout);}
 else {
  const AVCodec *codec=avcodec_find_decoder(in.f[2]);if(!codec)die("decoder unavailable");
  dec=avcodec_alloc_context3(codec);if(!dec)die("decoder alloc");
  uint8_t *copy=av_memdup(extra,in.f[19]+AV_INPUT_BUFFER_PADDING_SIZE);if(!copy)die("extra copy");
  paramsof(par,&in,copy);ck(avcodec_parameters_to_context(dec,par),"decoder parameters");dec->pkt_timebase=(AVRational){in.f[13],in.f[14]};dec->thread_count=1;ck(avcodec_open2(dec,codec,NULL),"decoder open");
 }
 Frame f;uint64_t count=0,outputs=0;int64_t last=-1;
 while(ioexact(stdin,&f,sizeof f,1)) {
  frame_profile(&f,&in,count,&last);ck(av_new_packet(p,f.size),"input allocation");ioexact(stdin,p->data,f.size,0);
  p->pts=f.pts;p->dts=f.dts;p->duration=f.duration;p->flags=f.flags;
  if(direct)send_packet(wit,p,outputs++);
  else {
   ck(avcodec_send_packet(dec,p),"decode send");ck(avcodec_receive_frame(dec,raw),"one decoded frame per source packet required");
   if(raw->flags&AV_FRAME_FLAG_CORRUPT||raw->decode_error_flags||raw->width!=in.f[3]||raw->height!=in.f[4]||raw->format!=in.f[5])die("INVALID_OR_CHANGED_DECODED_SOURCE");
   raw->pts=f.pts;raw->duration=f.duration;AVFrame *frame=av_frame_clone(raw);if(!frame)die("clone frame");
   if(in.f[2]==AV_CODEC_ID_MJPEG) {
    AVFrame *g=av_frame_alloc();if(!g)die("range frame");g->format=AV_PIX_FMT_YUV422P;g->width=frame->width;g->height=frame->height;
    ck(av_frame_get_buffer(g,32),"range buffer");ck(av_frame_copy_props(g,frame),"range props");
    if(!range_ctx){
     range_ctx=sws_getContext(frame->width,frame->height,frame->format,g->width,g->height,g->format,SWS_BICUBIC,NULL,NULL,NULL);if(!range_ctx)die("sws init");
     const int *coeff=sws_getCoefficients(SWS_CS_DEFAULT);ck(sws_setColorspaceDetails(range_ctx,coeff,frame->color_range==AVCOL_RANGE_JPEG,coeff,0,0,1<<16,1<<16),"range policy");
    }
    if(sws_scale(range_ctx,(const uint8_t*const*)frame->data,frame->linesize,0,frame->height,g->data,g->linesize)!=g->height)die("sws scale");
    g->color_range=AVCOL_RANGE_MPEG;av_frame_free(&frame);frame=g;
   }
   if(crop){frame->crop_left=x;frame->crop_top=y;frame->crop_right=frame->width-x-w;frame->crop_bottom=frame->height-y-h;ck(av_frame_apply_cropping(frame,AV_FRAME_CROP_UNALIGNED),"exact crop");}
   if(!enc) {
    const AVCodec *codec=avcodec_find_encoder(AV_CODEC_ID_FFV1);if(!codec)die("FFV1 unavailable");enc=avcodec_alloc_context3(codec);if(!enc)die("encoder alloc");
    enc->width=frame->width;enc->height=frame->height;enc->pix_fmt=frame->format;enc->time_base=(AVRational){in.f[13],in.f[14]};enc->framerate=(AVRational){in.f[15],in.f[16]};enc->sample_aspect_ratio=frame->sample_aspect_ratio;
    enc->color_range=frame->color_range;enc->color_primaries=frame->color_primaries;enc->color_trc=frame->color_trc;enc->colorspace=frame->colorspace;enc->chroma_sample_location=frame->chroma_location;
    enc->level=3;enc->gop_size=12;enc->thread_count=0;enc->flags|=AV_CODEC_FLAG_FRAME_DURATION;
    ck(avcodec_open2(enc,codec,NULL),"FFV1 encoder open");avcodec_parameters_free(&par);par=avcodec_parameters_alloc();if(!par)die("encoder params alloc");ck(avcodec_parameters_from_context(par,enc),"encoder parameters");if(par->nb_coded_side_data)die("UNSUPPORTED_STREAM_SIDE_DATA");
    output=infoof(par,enc->time_base,enc->framerate,in.origin);stream_profile(&output,0);
    witness_begin(wit,&output,par->extradata);put(&output,sizeof output);put(par->extradata,par->extradata_size);flush(stdout);
   }
   if(frame->width!=enc->width||frame->height!=enc->height||frame->format!=enc->pix_fmt||frame->color_range!=enc->color_range||frame->color_primaries!=enc->color_primaries||frame->color_trc!=enc->color_trc||frame->colorspace!=enc->colorspace||frame->chroma_location!=enc->chroma_sample_location||av_cmp_q(frame->sample_aspect_ratio,enc->sample_aspect_ratio))die("UNSUPPORTED_DYNAMIC_STREAM_METADATA");
   if(oracle)framehash(oracle,frame,(int)count,"actual_encoder_input");
   ck(avcodec_send_frame(enc,frame),"FFV1 send");av_frame_free(&frame);
   int ret;while((ret=avcodec_receive_packet(enc,encoded))>=0){send_packet(wit,encoded,outputs++);av_packet_unref(encoded);}
   if(ret!=AVERROR(EAGAIN))ck(ret,"FFV1 receive");
   if(outputs!=count+1)die("UNSUPPORTED_ENCODER_DELAY");
   av_frame_unref(raw);int ret2=avcodec_receive_frame(dec,raw);if(ret2!=AVERROR(EAGAIN))die("UNSUPPORTED_MULTIFRAME_INPUT");
  }
  count++;av_packet_unref(p);
 }
 if(!count)die("EMPTY_STREAM");
 if(enc){ck(avcodec_send_frame(enc,NULL),"FFV1 flush");if(avcodec_receive_packet(enc,encoded)!=AVERROR_EOF)die("UNSUPPORTED_FLUSH_OR_DELAYED_PACKET");}
 witness_end(wit);if(oracle)fileclose(oracle);flush(stdout);sws_freeContext(range_ctx);
 fprintf(stderr,"STORAGE_SOURCE_METRICS {\"packets\":%"PRIu64",\"native_vmhwm_kib\":%ld}\n",outputs,vmhwm());
 avcodec_free_context(&dec);avcodec_free_context(&enc);avcodec_parameters_free(&par);av_packet_free(&p);av_packet_free(&encoded);av_frame_free(&raw);av_free(extra);
}
typedef struct {int fd;int64_t pos;uint64_t bytes,writes,seeks;int64_t fail_after;int chunk_limit;FILE*trace;AVIOContext*pb;} IO;
static int wr(void *o,const uint8_t *b,int n) {
 IO *x=o;int done=0;struct stat st;
 /* No native path may overwrite persisted bytes, including trailer/close.
  * AVIO is nonseekable and the OS FD uses O_APPEND in EXP-4. */
 if(fstat(x->fd,&st)||st.st_size!=x->pos||(x->pb&&x->pb->pos!=x->pos))return AVERROR(EIO);
 while(done<n){
  if(x->fail_after>=0&&x->bytes>=(uint64_t)x->fail_after)return AVERROR(EIO);
  size_t request=n-done;if(x->chunk_limit>0&&request>(size_t)x->chunk_limit)request=x->chunk_limit;
  if(x->fail_after>=0&&request>(uint64_t)x->fail_after-x->bytes)request=x->fail_after-x->bytes;
  ssize_t r=write(x->fd,b+done,request);if(r<0&&errno==EINTR)continue;
  if(r<=0)return AVERROR(r<0?errno:EIO);
  done+=r;x->pos+=r;x->bytes+=r;x->writes++;
 }
 return n;
}
static int64_t sk(void*o,int64_t p,int w){
 IO*x=o;(void)p;if(w==AVSEEK_SIZE){struct stat st;if(fstat(x->fd,&st))return AVERROR(errno);return st.st_size;}
 if((w&~AVSEEK_FORCE)==SEEK_SET&&p==x->pos)return x->pos;
 x->seeks++;fprintf(stderr,"APPEND_GUARD_REJECT target=%"PRId64" current=%"PRId64"\n",p,x->pos);return AVERROR(EPERM); /* deny EVERY header/body rewrite */
}
static int64_t monotonic_us(void){struct timespec ts;if(clock_gettime(CLOCK_MONOTONIC,&ts))die("clock");return (int64_t)ts.tv_sec*1000000+ts.tv_nsec/1000;}
static void checkpoint(AVFormatContext*out,IO*io,uint64_t n,int control) {
 ck(av_write_frame(out,NULL),"checkpoint close cluster");avio_flush(out->pb);ck(out->pb->error,"checkpoint flush");
 uint64_t event[2]={n,(uint64_t)io->pos};size_t done=0;
 while(done<sizeof event){ssize_t r=write(control,(char*)event+done,sizeof event-done);if(r<0&&errno==EINTR)continue;if(r<=0)die("checkpoint notification");done+=r;}
 char ack;ssize_t r;do{r=read(control,&ack,1);}while(r<0&&errno==EINTR);
 if(r!=1||ack!='K')die("checkpoint journal refused");
}
static long vmhwm(void){char l[512];long value=-1;FILE*f=fopen("/proc/self/status","r");if(!f)return -1;while(fgets(l,sizeof l,f))if(sscanf(l,"VmHWM: %ld kB",&value)==1)break;fclose(f);return value;}

static void writer(int ac,char**av){
 if(ac!=8)die("write VIDEO RESULT FREE_OVERRIDE FAIL_AFTER CHUNK_LIMIT CLOSE_FAIL");int live=1;int64_t free_override=strtoll(av[4],NULL,10);
 setvbuf(stdin,NULL,_IONBF,0);
 Info info;ioexact(stdin,&info,sizeof info,0);
 stream_profile(&info,0);
 uint8_t*extra=av_mallocz(info.f[19]+AV_INPUT_BUFFER_PADDING_SIZE);if(!extra)die("extra allocation");ioexact(stdin,extra,info.f[19],0);
 const char *name=av[2],*vfd=getenv("VRECORDER_VIDEO_FD"),*cfd=getenv("VRECORDER_CHECKPOINT_FD");
 int fd=vfd?dup(atoi(vfd)):open(name,O_WRONLY|O_CREAT|O_EXCL|O_NOFOLLOW,0600);if(fd<0)die("video create");
 int control=cfd?atoi(cfd):-1;int64_t interval=getenv("VRECORDER_CHECKPOINT_US")?strtoll(getenv("VRECORDER_CHECKPOINT_US"),NULL,10):1000000;
 uint64_t byte_limit=getenv("VRECORDER_CHECKPOINT_BYTES")?strtoull(getenv("VRECORDER_CHECKPOINT_BYTES"),NULL,10):67108864;
 if(interval<1000||interval>60000000||byte_limit<1024||byte_limit>67108864)die("checkpoint configuration");
 int64_t checkpoint_time=monotonic_us();uint64_t checkpoint_bytes=0,checkpoint_n=0,payload_bytes=0;
 IO io={.fd=fd,.trace=NULL,.fail_after=strtoll(av[5],NULL,10),.chunk_limit=atoi(av[6])};AVFormatContext*out=NULL;ck(avformat_alloc_output_context2(&out,NULL,"matroska",name),"alloc output");
 AVStream*s=avformat_new_stream(out,NULL);if(!s)die("stream allocation");paramsof(s->codecpar,&info,extra);s->time_base=(AVRational){info.f[13],info.f[14]};s->avg_frame_rate=(AVRational){1,1000000}; /* private sentinel forces explicit positive BlockDuration */s->sample_aspect_ratio=s->codecpar->sample_aspect_ratio;
 if(live)av_dict_set(&out->metadata,"title","EXP32_DURATION_RESERVATION_______________________________________",0);
 uint8_t*buf=av_malloc(32768);if(!buf)die("avio allocation");out->pb=avio_alloc_context(buf,32768,1,&io,NULL,wr,sk);if(!out->pb)die("avio context allocation");out->pb->seekable=0;io.pb=out->pb;out->flags|=AVFMT_FLAG_CUSTOM_IO;
 AVDictionary*opt=NULL;av_dict_set(&opt,"live",live?"1":"0",0);av_dict_set(&opt,"cues_to_front","0",0);av_dict_set(&opt,"reserve_index_space","0",0);av_dict_set(&opt,"cluster_time_limit","32767",0);av_dict_set(&opt,"cluster_size_limit","1048576",0);
 ck(avformat_write_header(out,&opt),"header");if(opt)die("unconsumed muxer option");avio_flush(out->pb);ck(out->pb->error,"initial header flush");out->pb->direct=1;
 AVPacket*p=av_packet_alloc();Frame fr;uint64_t index=0,keyframes=0,free_checks=0;int64_t last=-1;int stopped=0;uint64_t maxpayload=0;
 for(;;){
  if(control>=0&&index>checkpoint_n) {
   int64_t remaining=interval-(monotonic_us()-checkpoint_time);
   if(remaining<=0){checkpoint(out,&io,index,control);checkpoint_n=index;checkpoint_bytes=payload_bytes;checkpoint_time=monotonic_us();continue;}
   struct pollfd pending={.fd=STDIN_FILENO,.events=POLLIN};int ready=poll(&pending,1,(remaining+999)/1000);
   if(ready<0){if(errno==EINTR)continue;die("checkpoint input poll");}if(!ready)continue;
  }
  if(!ioexact(stdin,&fr,sizeof fr,1))break;
  frame_profile(&fr,&info,index,&last);
  int64_t a,b,c;const char *valid=exact(fr.pts,fr.dts,fr.duration,info.f[13],info.f[14],info.origin,fr.semantics,&a,&b,&c);if(strcmp(valid,"EXACT"))die(valid);
  /* Variable-size admission is checked before allocation or payload write.
   * Worst next cue: BB(2)+B3(10)+B7(2)+F7(3)+F1(10)+F0(10)=37 B,
   * conservatively 64 B per accepted key packet, plus 12 B Cues envelope.
   * A future journal/publication layer is NOT implemented by this guard. */
  struct statvfs fs;if(fstatvfs(fd,&fs))die("statvfs");
  __int128 freebytes=free_override>=0?free_override:(__int128)fs.f_bavail*fs.f_frsize;
  __int128 need=(__int128)64*(keyframes+!!(fr.flags&1))+18+2*1048576+2*MAXPAY+65536+65536+360448+fr.size;
  free_checks++;
  if(freebytes<need){stopped=1;break;}
  ck(av_new_packet(p,fr.size),"packet allocation");ioexact(stdin,p->data,fr.size,0);p->pts=a;p->dts=b;p->duration=c;p->flags=fr.flags;p->stream_index=0;
  ck(av_write_frame(out,p),"packet write");ck(out->pb->error,"packet output");if(io.seeks)die("FORBIDDEN_NATIVE_SEEK");maxpayload=FFMAX(maxpayload,fr.size);last=a;keyframes+=!!(fr.flags&1);index++;payload_bytes+=fr.size+192;av_packet_unref(p);
  if(control>=0&&(monotonic_us()-checkpoint_time>=interval||payload_bytes-checkpoint_bytes>=byte_limit)) {
   checkpoint(out,&io,index,control);checkpoint_n=index;checkpoint_bytes=payload_bytes;checkpoint_time=monotonic_us();
  }
 }
 if(control>=0&&index>checkpoint_n)checkpoint(out,&io,index,control);
 ck(av_write_trailer(out),"trailer");avio_flush(out->pb);ck(out->pb->error,"output flush");if(io.seeks)die("FORBIDDEN_NATIVE_SEEK");if(close(fd)||atoi(av[7]))die("OUTPUT_CLOSE_ERROR");
 FILE*r=newfile(av[3]);struct rusage u;getrusage(RUSAGE_SELF,&u);
 fprintf(r,"{\"packets\":%"PRIu64",\"keyframes\":%"PRIu64",\"live\":%d,\"write_calls\":%"PRIu64",\"seek_calls\":%"PRIu64",\"logical_write_bytes\":%"PRIu64",\"post_exec_vmhwm_kib\":%ld,\"ru_maxrss_kib\":%ld,\"maximum_payload_bytes\":%"PRIu64",\"free_space_checks\":%"PRIu64",\"stopped_for_space\":%d}\n",index,keyframes,live,io.writes,io.seeks,io.bytes,vmhwm(),u.ru_maxrss,maxpayload,free_checks,stopped);fileclose(r);
 av_freep(&out->pb->buffer);avio_context_free(&out->pb);avformat_free_context(out);av_packet_free(&p);if(stopped)die("INSUFFICIENT_SPACE_BEFORE_PAYLOAD");
}

/* Read-only CRC + real FFV1 pixel decode from streamed MKV blocks. No Matroska
 * demux index can grow in RAM: the bounded Python parser supplies the blocks. */
static uint64_t verify_ns(void) {struct timespec t;if(clock_gettime(CLOCK_MONOTONIC,&t))die("verify clock");return (uint64_t)t.tv_sec*1000000000+t.tv_nsec;}
static void verify(void) {
 uint64_t started=verify_ns(),crc_ns=0,decode_ns=0,mark;
 Info info;ioexact(stdin,&info,sizeof info,0);stream_profile(&info,0);
 uint8_t *extra=av_mallocz(info.f[19]+AV_INPUT_BUFFER_PADDING_SIZE);if(!extra)die("verify allocation");ioexact(stdin,extra,info.f[19],0);
 mark=verify_ns();unsigned header_crc=av_crc(av_crc_get_table(AV_CRC_32_IEEE),0,extra,info.f[19]);crc_ns+=verify_ns()-mark;
 AVCodecParameters *par=avcodec_parameters_alloc();if(!par)die("verify codecpar");paramsof(par,&info,extra);
 const AVCodec *codec=avcodec_find_decoder(AV_CODEC_ID_FFV1);AVCodecContext *dec=avcodec_alloc_context3(codec);if(!dec)die("verify decoder");
 ck(avcodec_parameters_to_context(dec,par),"verify parameters");dec->thread_count=1;ck(avcodec_open2(dec,codec,NULL),"verify decoder open");
 AVPacket *p=av_packet_alloc();AVFrame *frame=av_frame_alloc();if(!p||!frame)die("verify packets");
 Frame f;uint64_t count=0,slices=0,bad=0,broken=0,decoded=0;int64_t last=-1;
 while(ioexact(stdin,&f,sizeof f,1)) {
  frame_profile(&f,&info,count,&last);ck(av_new_packet(p,f.size),"verify packet allocation");ioexact(stdin,p->data,f.size,0);
  mark=verify_ns();int end=p->size;
  while(end>0){if(end<8){broken++;break;}unsigned len=AV_RB24(p->data+end-8)+8;if(len>(unsigned)end||len<8){broken++;break;}
   bad+=!!av_crc(av_crc_get_table(AV_CRC_32_IEEE),0,p->data+end-len,len);slices++;end-=len;}
  crc_ns+=verify_ns()-mark;mark=verify_ns();p->pts=f.pts;p->dts=f.dts;p->duration=f.duration;p->flags=f.flags;
  ck(avcodec_send_packet(dec,p),"verify pixel decode send");int ret;
  while((ret=avcodec_receive_frame(dec,frame))>=0){if(frame->flags&AV_FRAME_FLAG_CORRUPT)die("CORRUPT_DECODED_FRAME");decoded++;av_frame_unref(frame);}
  if(ret!=AVERROR(EAGAIN))ck(ret,"verify pixel decode receive");decode_ns+=verify_ns()-mark;count++;av_packet_unref(p);
 }
 mark=verify_ns();ck(avcodec_send_packet(dec,NULL),"verify pixel decode flush");if(avcodec_receive_frame(dec,frame)!=AVERROR_EOF)die("UNSUPPORTED_DELAYED_DECODE");decode_ns+=verify_ns()-mark;
 printf("{\"packets\":%"PRIu64",\"decoded_frames\":%"PRIu64",\"slices\":%"PRIu64",\"bad_count\":%"PRIu64",\"broken_chains\":%"PRIu64",\"header_crc\":%u,\"native_vmhwm_kib\":%ld,\"crc_ns\":%"PRIu64",\"decode_ns\":%"PRIu64",\"verify_wall_ns\":%"PRIu64"}\n",count,decoded,slices,bad,broken,header_crc,vmhwm(),crc_ns,decode_ns,verify_ns()-started);flush(stdout);
 av_packet_free(&p);av_frame_free(&frame);avcodec_free_context(&dec);avcodec_parameters_free(&par);
 if(!count||count!=decoded||bad||broken||header_crc)die("CRC_OR_DECODE_VERIFICATION_FAILED");
}

int main(int argc,char **argv) {
 uint16_t endian=1;if(*(uint8_t*)&endian!=1)die("UNSUPPORTED_ENDIAN");
 if(avformat_version()!=AV_VERSION_INT(62,12,102)||avcodec_version()!=AV_VERSION_INT(62,28,102)||avutil_version()!=AV_VERSION_INT(60,26,102)||swscale_version()!=AV_VERSION_INT(9,5,102))die("UNSUPPORTED_FFMPEG_RUNTIME");
 av_log_set_level(AV_LOG_WARNING);av_log_set_callback(log_callback);signal(SIGPIPE,SIG_IGN);
 if(argc<2)die("mode required");
 if(!strcmp(argv[1],"demux-v3"))demux_v3();
 else if(!strcmp(argv[1],"source"))source(argc,argv);
 else if(!strcmp(argv[1],"write"))writer(argc,argv);
 else if(!strcmp(argv[1],"verify")&&argc==2)verify();
 else if(!strcmp(argv[1],"guard-test")&&argc==3){int fd=open(argv[2],O_RDWR|O_CREAT|O_EXCL,0600);if(fd<0)die("guard fixture");IO io={.fd=fd,.fail_after=-1};uint8_t*buf=av_malloc(32768);AVIOContext*pb=avio_alloc_context(buf,32768,1,&io,NULL,wr,sk);if(!pb)die("guard avio");pb->seekable=0;pb->direct=1;io.pb=pb;avio_write(pb,(const uint8_t*)"old",3);avio_flush(pb);ck(pb->error,"guard initial");if(avio_seek(pb,0,SEEK_SET)>=0||io.seeks!=1)die("seek escaped");io.pos=0;if(wr(&io,(const uint8_t*)"new",3)>=0)die("rewrite escaped");if(close(fd))die("guard close");}
 else die("unknown mode");if(atomic_load(&log_errors))die("FFMPEG_REPORTED_ERRORS");return 0;
}
