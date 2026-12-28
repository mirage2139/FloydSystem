"""FloydNV's passenger composition on one responsive, non-scrolling canvas."""
from __future__ import annotations

from dataclasses import dataclass
import math
from .passenger_board import BG, INK, SOFT, RULE, SIGNAL, MODE_LABELS, _label, _font
from .station_context import offset_metres, _draw_plot

PANEL = "#20252d"
DARK = "#191d24"
VIDEO_BG = "#090b0f"
BOX = tuple[int, int, int, int]


@dataclass(frozen=True)
class Layout:
    size: tuple[int, int]
    portrait: bool
    name: BOX
    clock: BOX
    status: BOX
    catalogue: BOX
    announcement: BOX
    video: BOX
    arrivals: BOX
    weather: BOX
    map: BOX
    footer: BOX
    scale: float


def viewport_extent(width, height, portrait=False):
    """Match the monitor's aspect ratio before rendering (not after adding strips)."""
    width, height = max(1, width), max(1, height)
    ratio = width / height
    # Extraordinarily thin windows can use a normal aspect with empty outer
    # margins. Ordinary monitors (including 16:10) fill their available pixels.
    if portrait:
        ratio = min(.92, max(.42, ratio))
        base=max(800,min(1080,width))
        return base, round(base / ratio)
    ratio = min(3.0, max(1.0, ratio))
    base=max(1440,min(1920,width))
    return base, round(base / ratio)


def _extras(data):
    rows = data.get("frequency_rows", [])
    first = 0 if data["rows"] else 4
    return rows[first:first+8], data.get("frequency_modes", [])[first:first+8]


def board_layout(data, portrait=False, extent=None):
    if extent is None:
        extent = (800,1120) if portrait else (1440,810)
    w, h = extent
    if portrait:
        scale = min(w/800,h/1120)
    else:
        scale = min(w/1440,h/810)
    px = lambda n: max(1, round(n*scale))
    m, gap = px(38), px(14 if portrait else 22)
    header = px(116 if portrait else 124)
    foot = h-px(52)
    top, bottom = header+px(14), foot-px(12)
    header_name = (m+px(65), px(13), w-px(282), header-px(10))
    clock = (w-px(177),px(9),w-m,px(71))
    status = (w-px(270),px(74),w-m,header-px(10))
    groups = len(data.get("route_groups",{}))
    ex, _ = _extras(data)
    desired_cat = px(66+42*max(1,groups)+24*math.ceil(len(ex)/2)+(28 if ex else 0))
    body = bottom-top
    if portrait:
        # Original reading order: station, route roster, accessible message,
        # next departure, meteorology and vicinity. Never append another screen.
        cat_h=min(round(body*(.23 if ex else .18)), max(round(body*.10),desired_cat))
        weather_h=px(105)
        arrival_h=min(round(body*.23),max(px(175),round(body*.205)))
        map_h=round(body*.16)
        sign_h=body-cat_h-arrival_h-weather_h-map_h-4*gap
        if sign_h < px(240):
            take=min(max(0,map_h-px(110)),px(240)-sign_h)
            map_h-=take
            sign_h+=take
        x,r=m,w-m
        cy=top
        cat=(x,cy,r,cy+cat_h)
        ay=cat[3]+gap
        ann=(x,ay,r,ay+sign_h)
        ry=ann[3]+gap
        arrivals=(x,ry,r,ry+arrival_h)
        wy=arrivals[3]+gap
        weather=(x,wy,r,wy+weather_h)
        map_box=(x,weather[3]+gap,r,bottom)
    else:
        mid=w//2
        left,right=(m,mid-gap),(mid+gap,w-m)
        cat_h=min(round(body*.45),max(px(100),desired_cat))
        cat=(left[0],top,left[1],top+cat_h)
        ann=(left[0],cat[3]+gap,left[1],bottom)
        # 16:9 retains generous room for the original map panel. At 16:10
        # and taller ratios it receives extra vertical space.
        arrival_h=min(round(body*.48),px(256)+max(0,body-px(614))//4)
        if not (data["rows"] or data.get("frequency_rows")):
            arrival_h=min(arrival_h,px(174))
        weather_h=px(120)
        arrivals=(right[0],top,right[1],top+arrival_h)
        weather=(right[0],arrivals[3]+gap,right[1],arrivals[3]+gap+weather_h)
        map_box=(right[0],weather[3]+gap,right[1],bottom)
    pad=px(14)
    video=(ann[0]+pad,ann[1]+px(42),ann[2]-pad,ann[3]-px(45))
    return Layout((w,h),portrait,header_name,clock,status,cat,ann,video,
                  arrivals,weather,map_box,(m,foot,w-m,h-px(7)),scale)


def _box(b, pad):
    return b[0]+pad,b[1]+pad,b[2]-pad,b[3]-pad


class Board:
    def __init__(self, data, layout, image):
        from PIL import ImageDraw
        self.data, self.layout, self.image = data,layout,image
        self.d=ImageDraw.Draw(image)
        self.s = layout.scale

    def p(self,n):
        return max(1,round(n*self.s))

    def text(self,b,value,size,color=INK,bold=False,align="left",wrap=False):
        if b[2]>b[0]+3 and b[3]>b[1]+3:
            _label(self.d,b,value,self.p(size),color,bold,align,wrap)

    def bar(self,b,color=RULE,width=1):
        self.d.line(b,fill=color,width=self.p(width))

    def header(self):
        l=self.layout; d=self.d; w,h=l.size; x,y,r,b=l.name
        # Original transit pole, not a fictional provider logo.
        p=self.p
        sx=x-p(57); sy=y+p(18)
        d.rounded_rectangle((sx,sy,sx+p(43),sy+p(42)),radius=p(9),outline=SIGNAL,width=p(3))
        d.line((sx+p(10),sy+p(13),sx+p(32),sy+p(13)),fill=SIGNAL,width=p(3))
        d.line((sx+p(10),sy+p(26),sx+p(26),sy+p(26)),fill=SIGNAL,width=p(3))
        d.line((sx+p(21),sy+p(42),sx+p(21),sy+p(64)),fill=SIGNAL,width=p(3))
        d.line((sx+p(8),sy+p(64),sx+p(34),sy+p(64)),fill=SIGNAL,width=p(3))
        self.text((x,y,r,y+p(30)),"ОСТАНОВКА",20,SOFT,True)
        self.text((x,y+p(28),r,b),self.data["name"],46,INK,True,wrap=True)
        self.text(l.clock,self.data["time"],49,INK,True,"right")
        status=self.data["status"]
        if status=="live":
            if self.data.get("preliminary"):
                subtitle="Предварительное расписание"
            else:
                subtitle="Прогноз обновлён" if any(row[4] for row in self.data["rows"]) else "По расписанию"
        else:
            subtitle="Прогноз устарел" if status=="stale" else "Нет данных о прибытии"
        self.text(l.status,subtitle,19,SIGNAL if status!="live" or self.data.get("preliminary") else SOFT,True,"right",True)
        divider=l.catalogue[1]-p(14)
        self.bar((p(38),divider,w-p(38),divider),RULE,2)
        if not l.portrait:
            self.bar((w//2,divider+p(20),w//2,l.announcement[3]),RULE)

    def catalogue(self):
        b=self.layout.catalogue; d=self.d; p=self.p; x,y,r,bottom=b
        self.text((x,y,r,y+p(35)),"МАРШРУТЫ",24,INK,True)
        groups=[(key,self.data["route_groups"][key]) for key in MODE_LABELS.values()
                if self.data.get("route_groups",{}).get(key)]
        ex,modes=_extras(self.data)
        if not groups and not ex:
            self.text((x,y+p(39),r,bottom),"Список маршрутов пока недоступен",26,SOFT,wrap=True)
            return
        y+=p(39)
        extra_rows=math.ceil(len(ex)/2)
        extra_h=min(round((bottom-y)*.44),p(25)+extra_rows*p(24)) if ex else 0
        # Long rosters don't push the sign video off the display.
        row_h=max(1, min(p(41),(bottom-y-extra_h-p(3))//max(1,len(groups))))
        label_w=min(p(176),(r-x)//3)
        for i,(kind,items) in enumerate(groups):
            t=y+i*row_h
            label="Тип не указан" if kind==MODE_LABELS["unknown"] else kind
            self.text((x,t,x+label_w,t+row_h),label,20,SOFT)
            shown=items[:12]
            suffix=f"  +{len(items)-len(shown)}" if len(items)>len(shown) else ""
            self.text((x+label_w,t,r,t+row_h),",  ".join(shown)+suffix,29,INK,True)
            if i+1<len(groups):
                self.bar((x,t+row_h,r,t+row_h))
        if ex:
            q=y+len(groups)*row_h+p(2)
            self.text((x,q,r,min(bottom,q+p(24))),"Интервалы по расписанию · не прогноз",17,SIGNAL,True)
            q+=p(25)
            available=max(1,(bottom-q)//max(1,extra_rows))
            cw=(r-x)//2
            for i,(route,dest,interval,window,_) in enumerate(ex):
                xx=x+(i%2)*cw
                yy=q+(i//2)*available
                self.text((xx,yy,xx+cw-p(8),min(bottom,yy+available)),f"{route} · {interval} · {window} · {dest}",16,SOFT)

    def announcement(self,caption,video_ready):
        x,y,r,b=self.layout.announcement; d=self.d; p=self.p
        has_row=bool(self.data["rows"])
        if video_ready:
            d.rounded_rectangle((x,y,r,b),radius=p(10),fill=PANEL)
            self.text((x+p(14),y,r-p(14),y+p(44)),"ЖЕСТОВОЕ ОБЪЯВЛЕНИЕ",20,SOFT,True)
            d.rectangle(self.layout.video,fill=VIDEO_BG)
            self.text((x+p(18),b-p(43),r-p(18),b-p(3)),caption,24,INK,True,wrap=True)
            return
        # A text announcement keeps the same location, without a huge empty
        # fake video surface or a claim that signing is currently playing.
        self.bar((x,y,r,y),RULE,2)
        self.text((x,y+p(10),r,y+p(50)),"ОБЪЯВЛЕНИЕ",23,INK,True)
        if has_row:
            row=self.data["rows"][0]
            mode=self.data.get("modes",[])
            kind=mode[0] if mode and mode[0]!=MODE_LABELS["unknown"] else "Маршрут"
            route,dest,value,note,realtime=row
            when=("Менее минуты" if value=="<1" else f"Через {value} мин") if realtime else f"По расписанию: {value}"
            # Compact active notice at the upper edge leaves a calm, dark
            # region for the actual reviewed video when it becomes available.
            a=y+p(54)
            # Even in a shallow portrait bay keep the notice entirely within
            # its allocated rectangle, with room for a textual media status.
            q=min(b-p(35),a+p(204))
            row_h=max(1,(q-a-p(12))//3)
            d.rounded_rectangle((x,a,r,q),radius=p(10),fill=PANEL)
            d.rectangle((x,a,x+p(5),q),fill=SIGNAL)
            self.text((x+p(20),a+p(4),r-p(20),a+p(4)+row_h),f"{kind} {route}",35,INK,True)
            self.text((x+p(20),a+p(4)+row_h,r-p(20),a+p(4)+2*row_h),dest,30,INK,False,wrap=True)
            self.text((x+p(20),a+p(4)+2*row_h,r-p(20),q-p(5)),when,31,SIGNAL,True)
            self.text((x,q+p(5),r,min(b,q+p(47))),"Жестовое видео недоступно · информация текстом",19,SOFT,wrap=True)
        elif self.data.get("frequency_rows"):
            self.text((x,y+p(55),r,min(b,y+p(105))),"Движение по интервалам",30,INK,True)
            self.text((x,y+p(106),r,min(b,y+p(160))),"Не является прогнозом прибытия транспорта.",22,SOFT,wrap=True)
        else:
            self.text((x,y+p(55),r,min(b,y+p(115))),"Нет актуального объявления",31,SOFT,True,wrap=True)
            self.text((x,y+p(118),r,min(b,y+p(174))),"Объявления появятся вместе с актуальными данными.",20,SOFT,wrap=True)

    def arrivals(self):
        x,y,r,b=self.layout.arrivals; d=self.d; p=self.p
        freq=self.data.get("frequency_rows",[])
        interval_only=not self.data["rows"] and bool(freq)
        rows=freq if interval_only else self.data["rows"]
        modes=self.data.get("frequency_modes",[]) if interval_only else self.data.get("modes",[])
        heading=("ИНТЕРВАЛЬНОЕ РАСПИСАНИЕ" if interval_only else "СЛЕДУЮЩЕЕ ПРИБЫТИЕ")
        self.text((x,y,r,y+p(34)),heading,24,INK,True)
        t=y+p(39)
        if not rows:
            status=self.data["status"]
            title={"live":"Пока нет рейсов","stale":"Прогноз устарел","unavailable":"Нет данных о прибытии"}[status]
            self.text((x,t,r,min(b,t+p(76))),title,36,SIGNAL,True,wrap=True)
            self.text((x,t+p(78),r,min(b,t+p(133))),"Время появится после обновления источника.",22,SOFT,wrap=True)
            return
        other=rows[1:4]
        min_row=p(24)
        first_h=max(p(87),min(p(132),b-t-p(5)-len(other)*min_row))
        end=t+first_h
        route,dest,value,note,realtime=rows[0]
        d.rounded_rectangle((x,t,r,end),radius=p(10),fill=PANEL)
        d.rectangle((x,t,x+p(5),end),fill=SIGNAL)
        split=x+round((r-x)*.47)
        mode=modes[0] if modes else MODE_LABELS["unknown"]
        self.text((x+p(16),t+p(4),split,t+p(34)),mode,20,SOFT)
        self.text((x+p(16),t+p(29),split,end-p(37)),route,68,INK,True)
        self.text((split,t+p(5),r-p(17),end-p(37)),value,68,SIGNAL,True,"right")
        self.text((x+round((r-x)*.67),end-p(39),r-p(17),end-p(7)),note,20,SOFT,False,"right")
        self.text((x+p(16),end-p(39),x+round((r-x)*.67)-p(8),end-p(7)),dest,23,INK,True)
        if not other:
            return
        yy=end+p(3)
        row_h=max(p(18),(b-yy)//len(other))
        for i,row in enumerate(other,1):
            t=yy+(i-1)*row_h
            route,dest,val,note,rt=row
            known=modes[i] if i<len(modes) else MODE_LABELS["unknown"]
            r1=x+p(73)
            r2=r-max(p(145),(r-x)//4)
            self.text((x,t,r1,t+row_h),route,26,INK,True)
            self.text((r1+p(5),t,r2,t+row_h),f"{known} · {dest}",18,SOFT)
            value=f"{val} {note}" if not interval_only else f"{val} · {note}"
            self.text((r2+p(4),t,r,t+row_h),value,21,INK,True,"right")
            if i<len(other):
                self.bar((x,t+row_h,r,t+row_h))

    def weather(self,temperature=None,detail=None):
        x,y,r,b=self.layout.weather; p=self.p
        self.bar((x,y,r,y),RULE,2)
        self.text((x,y+p(5),r,y+p(34)),"ПОГОДА У ОСТАНОВКИ",21,INK,True)
        values=[temperature or "—","—","—","—"]
        if detail is not None:
            values[0]=detail.temperature
            for fact in detail.details:
                if fact.startswith("Ветер "):
                    values[2]=fact[len("Ветер "):]
                elif fact.startswith("Влажность "):
                    values[3]=fact[len("Влажность "):]
                else:
                    values[1]=fact
        labels=("Температура","Условия","Ветер","Влажность")
        weights=(.25,.31,.22,.22)
        pos=x
        for i,(label,value,weight) in enumerate(zip(labels,values,weights)):
            end=r if i==3 else pos+round((r-x)*weight)
            self.text((pos,y+p(35),end-p(8),y+p(60)),label,18,SOFT)
            self.text((pos,y+p(58),end-p(8),b-p(27)),value,28,INK,True)
            pos=end
        source=f"{detail.source} · {detail.age_minutes} мин назад" if detail is not None else (
            "Остальные показатели отсутствуют" if temperature else "Погода не подключена либо данные устарели")
        self.text((x,b-p(26),r,b),source,15,SOFT)

    def map(self,station=None,raster=None):
        from PIL import ImageOps
        x,y,r,b=self.layout.map; p=self.p
        self.bar((x,y,r,y),RULE,2)
        self.text((x,y+p(5),r,y+p(35)),"КАРТА ОСТАНОВКИ" if raster else "ОСТАНОВКИ РЯДОМ",21,INK,True)
        t=y+p(40)
        if raster is None and station is None:
            self.text((x,t,r,min(b,t+p(58))),"Карта не подключена",24,SOFT)
            return
        if raster is not None:
            # Original provider marks survive the resize: no crops or overlays.
            picture_end=r if station is None else x+round((r-x)*.65)-p(8)
            box=(x,t,picture_end,b-p(27))
            if box[2]>box[0] and box[3]>box[1]:
                thumb=ImageOps.contain(raster.image,(box[2]-box[0],box[3]-box[1]))
                self.image.paste(thumb,(box[0]+(box[2]-box[0]-thumb.width)//2,
                                        box[1]+(box[3]-box[1]-thumb.height)//2))
            self.text((x,b-p(26),r,b),f"{raster.credit} · {raster.licence} · {raster.as_of}",14,SOFT)
            legend=picture_end+p(14)
        else:
            # Schematic only: true relative distances, no invented roads or GPS.
            picture_end=x+round((r-x)*.46)
            box=(x,t,picture_end,b-p(27))
            if box[2]-box[0]>100 and box[3]-box[1]>75:
                _draw_plot(self.d,box,station)
            self.text((x,b-p(26),r,b),f"Схема · {station.credit} · {station.licence} · {station.date}",14,SOFT)
            legend=picture_end+p(14)
        if station is not None:
            available=b-p(28)-t
            if raster is not None:
                available-=p(18)
            rows=[station.origin,*station.nearby]
            line=max(p(10),available//len(rows))
            for i,point in enumerate(rows):
                q=t+i*line
                offset="Здесь" if i==0 else f"{round(math.hypot(*offset_metres(station.origin,point))/10)*10} м"
                number="●" if i==0 else str(i)
                self.text((legend,q,legend+p(24),q+line),number,19,SIGNAL if i==0 else SOFT,True)
                self.text((legend+p(25),q,r-p(67),q+line),point.name,19,INK,True if i==0 else False)
                self.text((r-p(65),q,r,q+line),offset,16,SOFT,False,"right")
            if raster is not None:
                self.text((legend,b-p(46),r,b-p(28)),station.credit+" · "+station.licence+" · "+station.date,12,SOFT)

    def footer(self,snapshot):
        x,y,r,b=self.layout.footer; p=self.p
        self.bar((x,y,r,y),RULE,2)
        self.text((x,y+p(3),r-p(174),b),(("Снимок табло · " if self.data["credit"] else "Снимок табло") if snapshot else "")+self.data["credit"],16,SOFT,wrap=True)
        self.text((r-p(174),y+p(3),r,b),"FLOYD SYSTEM",15,SOFT,True,"right")


def paste_frame(image, frame, layout):
    from PIL import ImageOps
    x,y,r,b=layout.video
    if r<=x or b<=y:
        return
    scaled=ImageOps.contain(frame,(r-x,b-y))
    image.paste(scaled,(x+(r-x-scaled.width)//2,y+(b-y-scaled.height)//2))


def render(data, *, portrait=False, extent=None, clip_frame=None, caption="", temperature=None,
           snapshot=False, video_ready=False, station_map=None, weather_detail=None, raster=None):
    from PIL import Image
    layout=board_layout(data,portrait,extent)
    canvas=Image.new("RGB",layout.size,BG)
    board=Board(data,layout,canvas)
    board.header()
    board.catalogue()
    board.announcement(caption,clip_frame is not None or video_ready)
    board.arrivals()
    board.weather(temperature,weather_detail)
    board.map(station_map,raster)
    board.footer(snapshot)
    if clip_frame is not None:
        paste_frame(canvas,clip_frame,layout)
    return canvas
