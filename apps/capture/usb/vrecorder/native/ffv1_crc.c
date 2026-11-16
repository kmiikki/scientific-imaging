/* Independent footer/CRC scan of LAB FFV1 v3 ec=1 packets, no pixel decode.
 * RFC9043 / FFmpeg find_next_slice: trailer=3 size+1 status+4 CRC, init CRC=0.
 * Not a general FFV1 header parser: explicit lab-format assumption required. */
#include <libavformat/avformat.h>
#include <libavutil/crc.h>
#include <libavutil/intreadwrite.h>
#include <stdio.h>
#include <string.h>
int main(int argc,char **argv){
    if(argc!=3 || strcmp(argv[1],"--assume-v3-ec1")){fprintf(stderr,"ffv1_crc --assume-v3-ec1 FILE\n");return 2;}
    av_log_set_level(AV_LOG_ERROR);
    AVFormatContext *in=NULL;AVPacket *p=av_packet_alloc();int r,video,n=0,slices=0,bad=0,broken=0,badframes=0;
    struct {int packet;long long pts;unsigned crc;} detail[20];
    if(avformat_open_input(&in,argv[2],NULL,NULL)<0)return 2;
    video=av_find_best_stream(in,AVMEDIA_TYPE_VIDEO,-1,-1,NULL,0);
    if(video<0 || in->streams[video]->codecpar->codec_id!=AV_CODEC_ID_FFV1)return 2;
    AVCodecParameters *c=in->streams[video]->codecpar;
    unsigned header_crc=av_crc(av_crc_get_table(AV_CRC_32_IEEE),0,c->extradata,c->extradata_size);
    printf("{\"assumption\":\"FFV1 v3 ec=1\",\"header_crc\":%u,\"bad_frames\":[",header_crc);
    while((r=av_read_frame(in,p))>=0){
        if(p->stream_index==video){
            int end=p->size,framebad=0;
            while(end>0){
                if(end<8){broken++;break;}
                unsigned len=AV_RB24(p->data+end-8)+8;
                if(len>(unsigned)end || len<8){broken++;break;}
                unsigned crc=av_crc(av_crc_get_table(AV_CRC_32_IEEE),0,p->data+end-len,len);
                if(crc){
                    if(bad<20){detail[bad].packet=n;detail[bad].pts=(long long)p->pts;detail[bad].crc=crc;}
                    bad++;framebad++;
                }
                slices++;end-=len;
            }
            if(framebad){printf("%s{\"packet\":%d,\"pts\":%lld,\"bad_slices\":%d}",badframes?",":"",n,(long long)p->pts,framebad);badframes++;}
            n++;
        }
        av_packet_unref(p);
    }
    printf("],\"bad_slices\":[");
    for(int i=0;i<bad && i<20;i++)printf("%s{\"packet\":%d,\"pts\":%lld,\"crc\":%u}",i?",":"",detail[i].packet,detail[i].pts,detail[i].crc);
    printf("],\"bad_frame_count\":%d,\"slice_details_truncated\":%s,\"packets\":%d,\"slices\":%d,\"bad_count\":%d,\"broken_chains\":%d,\"read_error\":%d}\n",badframes,bad>20?"true":"false",n,slices,bad,broken,r==AVERROR_EOF?0:r);
    av_packet_free(&p);avformat_close_input(&in);return bad||broken||header_crc||r!=AVERROR_EOF?1:0;
}
