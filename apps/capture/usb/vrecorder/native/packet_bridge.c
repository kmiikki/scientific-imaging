/* Lab-only FFV1 NUT demux / independent MKV mux helper. Wire protocol is
 * versioned, little-endian, same-host only. No camera API exists here. */
#include <libavformat/avformat.h>
#include <libavcodec/avcodec.h>
#include <libavutil/mem.h>
#include <libavutil/error.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <signal.h>
#include <sys/resource.h>
#include <errno.h>

#define MAGIC 0x31524756
#define MAX_PACKET (32*1024*1024)
typedef struct {int32_t magic,version,codec,w,h,format,range,primaries,trc,space,chroma,sar_n,sar_d,tb_n,tb_d,avg_n,avg_d,rate_n,rate_d,extra;} Info;
typedef struct {uint32_t size,flags;int64_t pts,dts,duration;} Frame;
_Static_assert(sizeof(Info)==80,"Info ABI");
_Static_assert(sizeof(Frame)==32,"Frame ABI");
static int read_exact(void *p,size_t n,int eof_ok){
    size_t got=fread(p,1,n,stdin);
    if(!got && feof(stdin) && eof_ok)return 0;
    return got==n?1:-1;
}
static int put(const void *p,size_t n){return fwrite(p,1,n,stdout)==n?0:-1;}
static void error(int code){char buf[128];av_strerror(code,buf,sizeof buf);fprintf(stderr,"bridge: %s\n",buf);}
static int demux(void){
    AVFormatContext *in=avformat_alloc_context();AVPacket *p=av_packet_alloc();int r,video;
    if(!in || !p)return 2;
    in->max_index_size=1024*1024;
    if((r=avformat_open_input(&in,"pipe:0",NULL,NULL))<0)goto done;
    if((r=avformat_find_stream_info(in,NULL))<0)goto done;
    video=av_find_best_stream(in,AVMEDIA_TYPE_VIDEO,-1,-1,NULL,0);
    if(video<0){r=video;goto done;}
    AVStream *s=in->streams[video];AVCodecParameters *c=s->codecpar;
    if(c->codec_id!=AV_CODEC_ID_FFV1 && c->codec_id!=AV_CODEC_ID_MJPEG){r=AVERROR(EINVAL);goto done;}
    Info info={MAGIC,2,c->codec_id,c->width,c->height,c->format,c->color_range,
        c->color_primaries,c->color_trc,c->color_space,c->chroma_location,
        c->sample_aspect_ratio.num,c->sample_aspect_ratio.den,s->time_base.num,s->time_base.den,
        s->avg_frame_rate.num,s->avg_frame_rate.den,s->r_frame_rate.num,s->r_frame_rate.den,c->extradata_size};
    if(put(&info,sizeof info)<0 || put(c->extradata,c->extradata_size)<0){r=AVERROR(EPIPE);goto done;}
    fflush(stdout);
    while((r=av_read_frame(in,p))>=0){
        if(p->stream_index==video){
            if(p->size>MAX_PACKET){r=AVERROR(EFBIG);break;}
            Frame f={p->size,p->flags,p->pts,p->dts,p->duration};
            if(put(&f,sizeof f)<0 || put(p->data,p->size)<0 || fflush(stdout)){r=AVERROR(EPIPE);break;}
        }
        av_packet_unref(p);
    }
    if(r==AVERROR_EOF)r=0;
done:
    if(r<0)error(r);
    av_packet_free(&p);avformat_close_input(&in);return r<0?2:0;
}
static int mux(const char *path,int fail_after,long byte_limit){
    Info i;Frame f;AVFormatContext *out=NULL;AVPacket *p=av_packet_alloc();int r=0,n=0,opened=0,read;
    int64_t origin=AV_NOPTS_VALUE,last=AV_NOPTS_VALUE;
    if(byte_limit>0){struct rlimit lim={(rlim_t)byte_limit,(rlim_t)byte_limit};setrlimit(RLIMIT_FSIZE,&lim);signal(SIGXFSZ,SIG_IGN);}
    if(read_exact(&i,sizeof i,0)!=1 || i.magic!=MAGIC || i.version!=2 || i.extra<0 || i.extra>MAX_PACKET || i.tb_n<=0 || i.tb_d<=0 || (i.codec!=AV_CODEC_ID_FFV1 && i.codec!=AV_CODEC_ID_MJPEG)){r=AVERROR(EINVAL);goto done;}
    uint8_t *extra=av_mallocz((size_t)i.extra+AV_INPUT_BUFFER_PADDING_SIZE);
    if(!extra){r=AVERROR(ENOMEM);goto done;}
    if(read_exact(extra,i.extra,0)!=1){av_free(extra);r=AVERROR(EINVAL);goto done;}
    if((r=avformat_alloc_output_context2(&out,NULL,"matroska",path))<0){av_free(extra);goto done;}
    AVStream *s=avformat_new_stream(out,NULL);if(!s){av_free(extra);r=AVERROR(ENOMEM);goto done;}
    AVCodecParameters *c=s->codecpar;
    c->codec_type=AVMEDIA_TYPE_VIDEO;c->codec_id=i.codec;c->codec_tag=0;c->width=i.w;c->height=i.h;c->format=i.format;
    c->color_range=i.range;c->color_primaries=i.primaries;c->color_trc=i.trc;c->color_space=i.space;c->chroma_location=i.chroma;
    c->sample_aspect_ratio=(AVRational){i.sar_n,i.sar_d};c->extradata=extra;c->extradata_size=i.extra;
    s->time_base=(AVRational){i.tb_n,i.tb_d};
    s->avg_frame_rate=(AVRational){i.avg_n,i.avg_d};s->r_frame_rate=(AVRational){i.rate_n,i.rate_d};
    while((read=read_exact(&f,sizeof f,1))==1){
        if(f.size>MAX_PACKET || f.pts==AV_NOPTS_VALUE || f.dts==AV_NOPTS_VALUE){r=AVERROR(EINVAL);break;}
        if((r=av_new_packet(p,f.size))<0)break;
        if(read_exact(p->data,f.size,0)!=1){r=AVERROR(EINVAL);break;}
        if(!opened){
            if(!(f.flags&AV_PKT_FLAG_KEY)){r=AVERROR(EINVAL);break;}
            if((r=avio_open(&out->pb,path,AVIO_FLAG_WRITE))<0)break;
            /* Bound Matroska cluster and suppress duration-sized cue arrays.
             * Lab live-style MKV is sequentially valid, without a seek index. */
            AVDictionary *options=NULL;
            av_dict_set(&options,"live","1",0);
            av_dict_set(&options,"cluster_size_limit","1048576",0);
            av_dict_set(&options,"cluster_time_limit","1000",0);
            r=avformat_write_header(out,&options);av_dict_free(&options);
            if(r<0)break;
            opened=1;origin=f.pts;
        }
        if(fail_after>0 && n>=fail_after){r=AVERROR(ENOSPC);break;}
        p->pts=f.pts-origin;p->dts=f.dts-origin;p->duration=f.duration;p->flags=f.flags;p->stream_index=0;
        last=f.pts;av_packet_rescale_ts(p,(AVRational){i.tb_n,i.tb_d},s->time_base);
        r=av_interleaved_write_frame(out,p);if(r<0)break;
        if(out->pb && out->pb->error<0){r=out->pb->error;break;}
        n++;av_packet_unref(p);
    }
    if(read<0 && r>=0)r=AVERROR(EINVAL);
    if(opened){int end=av_write_trailer(out);if(r>=0 && end<0)r=end;
        if(out->pb && out->pb->error<0 && r>=0)r=out->pb->error;}
done:
    if(r<0)error(r);
    if(out && out->pb){int close=avio_closep(&out->pb);if(r>=0 && close<0)r=close;}
    fprintf(!strcmp(path,"pipe:1")?stderr:stdout,"{\"muxed_packets\":%d,\"first_input_pts\":%lld,\"last_input_pts\":%lld,\"error_code\":%d}\n",n,(long long)origin,(long long)last,r);fflush(stdout);
    av_packet_free(&p);avformat_free_context(out);return r<0?2:0;
}
int main(int argc,char **argv){
    av_log_set_level(AV_LOG_ERROR);signal(SIGPIPE,SIG_IGN);
    uint16_t endian=1;if(*(uint8_t*)&endian!=1)return 2;
    if(argc==2 && !strcmp(argv[1],"demux"))return demux();
    if(argc>=3 && !strcmp(argv[1],"mux"))return mux(argv[2],argc>3?atoi(argv[3]):0,argc>4?atol(argv[4]):0);
    fprintf(stderr,"usage: packet_bridge demux | mux OUTPUT [fail-after-packets] [file-byte-limit]\n");return 2;
}
