"""Exact PTS statistics with disk-backed intervals and bounded SQLite cache."""
import math
from pathlib import Path
import sqlite3
import tempfile
import time


def analyze_disk(path, image,deadline=None):
    if deadline is not None and time.monotonic()>deadline:raise TimeoutError('PTS analysis deadline exceeded')
    # Rows and sorting scale on disk, never as a Python frame list.
    with tempfile.TemporaryDirectory(prefix='session-pts-',dir=Path(path).parent) as tmp:
        db=sqlite3.connect(str(Path(tmp)/'intervals.sqlite'))
        try:
            if deadline is not None:db.set_progress_handler(lambda:int(time.monotonic()>deadline),1000)
            db.execute('PRAGMA cache_size=-2048');db.execute('PRAGMA temp_store=FILE')
            db.execute('CREATE TABLE intervals(i INTEGER, dt REAL, p REAL)')
            n=0;first=second=last=None;mean=m2=0.
            with open(path) as stream:
                for line in stream:
                    if line.startswith('#'):continue
                    value=float(line)
                    if not math.isfinite(value):raise ValueError('non-finite PTS')
                    if last is None:first=value
                    else:
                        dt=value-last
                        if dt<0:raise ValueError('non-monotonic PTS')
                        db.execute('INSERT INTO intervals VALUES (?,?,?)',(n-1,dt,last))
                        delta=dt-mean;mean+=delta/n;m2+=delta*(dt-mean)
                        if n==1:second=value
                    last=value;n+=1
                    if n%4096==0:
                        if deadline is not None and time.monotonic()>deadline:raise TimeoutError('PTS analysis deadline exceeded')
                        db.commit()
            db.commit()
            if n<2:raise ValueError('need at least two packets')
            db.execute('CREATE INDEX ordered_dt ON intervals(dt)')
            def percentile(p,tail=False):
                count=n-2 if tail else n-1
                rank=(count-1)*p/100;lo=math.floor(rank);hi=math.ceil(rank)
                where='WHERE i>0' if tail else ''
                a=db.execute(f'SELECT dt FROM intervals {where} ORDER BY dt LIMIT 1 OFFSET ?',(lo,)).fetchone()[0]
                b=db.execute(f'SELECT dt FROM intervals {where} ORDER BY dt LIMIT 1 OFFSET ?',(hi,)).fetchone()[0]
                return a+(b-a)*(rank-lo)
            minimum,maximum=db.execute('SELECT min(dt),max(dt) FROM intervals').fetchone()
            percentiles={str(p):percentile(p) for p in (1,5,50,95,99)}
            result=dict(frames=n,intervals=n-1,first_pts_ms=first,second_pts_ms=second,last_pts_ms=last,
                duration_ms=last-first,measured_fps=(n-1)*1000/(last-first),startup_gap=None,
                dt=dict(intervals=n-1,min_ms=minimum,max_ms=maximum,mean_ms=mean,median_ms=percentiles['50'],
                        std_population_ms=math.sqrt(m2/(n-1)),percentiles_ms=percentiles),
                most_common_dt=[dict(dt_ms=d,count=c,fraction=c/(n-1)) for d,c in
                    db.execute('SELECT dt,count(*) FROM intervals GROUP BY dt ORDER BY count(*) DESC,dt LIMIT 10')],
                largest_gaps=[dict(from_frame=i,to_frame=i+1,dt_ms=d,from_pts_ms=p,to_pts_ms=p+d) for i,d,p in
                    db.execute('SELECT i,dt,p FROM intervals ORDER BY dt DESC,i LIMIT 10')],frame_index_base=0,
                storage='disk-backed SQLite; 2 MiB cache; no duration-sized Python frame list')
            # Fixed 100 histogram bins, including arbitrarily large runtime gaps.
            import matplotlib
            matplotlib.use('Agg')
            import matplotlib.pyplot as plt
            span=max(maximum-minimum,1.);width=span/100
            counts=[0]*100
            for index,count in db.execute('SELECT min(99,CAST((dt-?)/? AS INTEGER)),count(*) FROM intervals GROUP BY 1',(minimum,width)):
                counts[index]=count
            fig,ax=plt.subplots();ax.bar([minimum+(i+.5)*width for i in range(100)],counts,width=width)
            ax.set(xlabel='Packet PTS interval (ms)',ylabel='Intervals',title=Path(path).stem)
            fig.tight_layout();fig.savefig(image);plt.close(fig)
            # Conservative startup candidate; recordings normally start after setup.
            if n>=10 and second-first>max(100,10*percentile(50,True)) and percentile(95,True)<=3*percentile(50,True):
                result['startup_gap']=dict(candidate=True,dt_ms=second-first,
                    measured_fps_excluding_startup=(n-2)*1000/(last-second))
            return result
        finally:db.close()
