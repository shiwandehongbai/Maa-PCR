"""Upstream full icon-pack matching and measured card-grid geometry.



Adapted from wbero LabyrinthCharacterIconMatcher/CharacterGridDetector/

BattleTeamRecognition in the pinned upstream snapshot, CC BY-NC-SA 4.0.

Resources are initialized at runtime by pcr_maa.character.dataset; sources are
recorded in docs/LABYRINTH_SOURCES.json and docs/LABYRINTH_UPSTREAM_PARITY.md.

No private captures or per-card learned templates are needed.

"""
from collections import Counter
from dataclasses import asdict,replace
import hashlib,json,math,re
from time import perf_counter
from .. import ocr_texts, player_log

import cv2
import numpy as np

from maa.custom_recognition import CustomRecognition

from ..frame_recognition import same_frame_context
from .batch import BatchStopped
from .ocr_evidence import remember as _remember_evidence
# Identity and the packed catalog live in the shared character layer; they are
# re-exported here because every existing caller imports them from this module.
from ..character.catalog import (PACK, IconCandidate, IconMask, IconMatch,
    canonical_id, game_unit_id, load_character_pack,
    resolve_character_name)

CALLBACK='LabyrinthCharacters'

CONFIDENCE=.35

RIVAL_MARGIN=.045

# One full-card read (page anchors, filter/count OCR and every visible portrait)
# is capped at this single-identity budget.  It stays the default of read().
READ_TIMEOUT_SECONDS=12

# A selection confirmation needs consecutive frames: the counter updates, the
# selection badge is drawn and the same business selection repeats.  The v0.2.9
# player log 072ac9b6 took 3 s, 7 s and 3 s for those three reads, so the old
# shared 12 s wait killed the last in-flight read although the screen already
# showed a valid 3/3 selection.  Only the post-selection confirmations use this
# longer budget; motion readback keeps its original 12 s deadline, and a shorter
# parent deadline or Stop still take priority.
SELECTION_CONFIRMATION_TIMEOUT_SECONDS=30

# A confirmation may re-issue exactly one read-only observation when a native
# dispatch overran its slot and the owner stopped idle.  The retry repeats no
# input, shares the same deadline, and a second stall stops the batch.
CHARACTER_READ_STALL_RETRIES=1

ATTRIBUTE_HUES={'FIRE':.021,'DARK':.729,'LIGHT':.104,'WIND':.271,'WATER':.604}

VIEWPORTS={'opening':(40,179,1200,404),'battle':(40,153,1200,344),
    'boss':(40,240,1200,257),'roster':(40,200,1200,385),'members':(46,530,740,147)}

FILTERS=('ALL','FIRE','WATER','WIND','LIGHT','DARK','EFFECTIVE_EFFECT')

_FILTER_X_BOUNDS=((70,150),(220,146),(366,146),(512,146),(658,146),(804,146),(950,160))

FILTER_RECTS=tuple((round(x*2/3),round(140*2/3),round(w*2/3),round(80*2/3))
    for x,w in _FILTER_X_BOUNDS)

FILTER_ROIS={'opening':[45,120,850,55],'battle':[40,85,750,75],'boss':[40,180,750,75]}
_FILTER_PATTERNS = {
    'ALL': ocr_texts.text('common.filter_all'),
    'FIRE': ocr_texts.text('labyrinth.filter.fire'),
    'WATER': ocr_texts.text('labyrinth.filter.water'),
    'WIND': ocr_texts.text('labyrinth.filter.wind'),
    'LIGHT': ocr_texts.text('labyrinth.filter.light'),
    'DARK': ocr_texts.text('labyrinth.filter.dark'),
    'EFFECTIVE_EFFECT': ocr_texts.text('labyrinth.filter.effective_effect'),
}
_FILTER_KEYS = {
    'ALL': 'common.filter_all',
    'FIRE': 'labyrinth.filter.fire',
    'WATER': 'labyrinth.filter.water',
    'WIND': 'labyrinth.filter.wind',
    'LIGHT': 'labyrinth.filter.light',
    'DARK': 'labyrinth.filter.dark',
    'EFFECTIVE_EFFECT': 'labyrinth.filter.effective_effect',
}
_FILTER_HEADER_PATTERNS = tuple(
    _FILTER_PATTERNS[name] if name != 'EFFECTIVE_EFFECT'
    else ocr_texts.text('labyrinth.filter.effective_label')
    for name in FILTERS)
_FILTER_THRESHOLD = .8

BOSS_TABS=tuple(tuple(round(v*2/3) for v in box) for box in ((98,150,195,65),(334,150,195,65),(571,150,195,65)))


def _round(value):return np.floor(np.asarray(value)+.5).astype(np.int64)


def _normal(value,low,high):return np.clip((value-low)/(high-low),0,1)


def _luminance(pixels):
    rgb=pixels.astype(np.int64,copy=False)
    return (rgb[...,0]*299+rgb[...,1]*587+rgb[...,2]*114+500)//1000


def _inside(box,shape):
    x,y,w,h=box
    return all(type(v) is int for v in box) and w>0 and h>0 and x>=0 and y>=0 and x+w<=shape[1] and y+h<=shape[0]


class IconMatcher:
    """Upstream coarse/fine correlation with per-character rivals.

    A caller-supplied roster is the run's joined characters and therefore the
    whole card pool of the team pages: both matching stages stay inside it.
    """

    def __init__(self,*,confidence=CONFIDENCE,margin=RIVAL_MARGIN):
        self.entries,self.images,self.names=load_character_pack()
        if not 0<=confidence<=1 or not 0<=margin<=1:raise ValueError('invalid_icon_gate')
        self.confidence,self.margin=confidence,margin
        self.expected={}
        for width,height in ((12,9),(20,12)):
            xr,yr=np.meshgrid(np.linspace(0,1,width),np.linspace(0,1,height))
            ix=_round(xr.ravel()*127);iy=20+_round(yr.ravel()*79)
            rgb=self.images[:,iy,ix,:].astype(np.int64)
            colors=rgb.astype(float)
            luma=_luminance(rgb).astype(float)
            horizontal=np.abs(_luminance(self.images[:,iy,np.minimum(ix+1,127),:])
                -_luminance(self.images[:,iy,np.maximum(ix-1,0),:]))
            vertical=np.abs(_luminance(self.images[:,np.minimum(iy+1,99),ix,:])
                -_luminance(self.images[:,np.maximum(iy-1,20),ix,:]))
            self.expected[width]=(xr.ravel(),yr.ravel(),colors,luma,(horizontal+vertical).astype(float))

    @staticmethod
    def _correlation(observed,expected):
        observed=observed-observed.mean(axis=0,keepdims=True)
        expected=expected-expected.mean(axis=1,keepdims=True)
        numerator=np.sum(expected*observed[None,...],axis=1)
        denominator=np.sqrt(np.sum(expected**2,axis=1)*np.sum(observed**2,axis=0))
        return np.divide(numerator,denominator,out=np.zeros_like(numerator),where=denominator>1e-9)

    def _scores(self,frame,box,mask,width,*,_prepared=None,_indices=None):
        if _prepared is None:_prepared=dict(frame=frame)
        if type(_prepared) is not dict or _prepared.get('frame') is not frame:
            raise BatchStopped('character_frame_unknown')
        x,y,w,h=box;top=y+int(_round(h*20/128));height=max(16,int(_round(h*80/128)))
        if not _inside((x,top,w,height),frame.shape):return np.zeros(len(self.entries))
        xr,yr,colors,luma,gradient=self.expected[width]
        if _indices is not None:
            colors=colors[_indices]
        kept=(yr>=mask.min_y)&(yr<=mask.max_y)
        if mask.right:kept&=xr<=.82
        if mask.top_left:kept&=~((xr<=.46)&(yr<=.38))
        if mask.top_right:kept&=~((xr>=.58)&(yr<=.42))
        if mask.bottom_left:kept&=~((xr<=.32)&(yr>=.72))
        if mask.bottom_band:kept&=yr<.74
        if kept.sum()<(8 if width==12 else 20):return np.zeros(len(self.entries))
        fx=x+_round(xr[kept]*(w-1));fy=top+_round(yr[kept]*(height-1))
        rgb=frame[fy,fx,::-1].astype(np.int64)
        observed=rgb.astype(float)
        color=np.clip(self._correlation(observed,colors[:,kept,:]).mean(axis=1),0,None)
        scores=color
        if width==20:
            if _indices is not None:
                luma,gradient=luma[_indices],gradient[_indices]

            actual_lum=_luminance(rgb).astype(float)
            horizontal=np.abs(_luminance(frame[fy,np.minimum(fx+1,x+w-1),::-1])
                -_luminance(frame[fy,np.maximum(fx-1,x),::-1]))
            vertical=np.abs(_luminance(frame[np.minimum(fy+1,top+height-1),fx,::-1])
                -_luminance(frame[np.maximum(fy-1,top),fx,::-1]))
            actual_grad=horizontal+vertical

            ls=np.clip(self._correlation(actual_lum[:,None],luma[:,kept,None])[:,0],0,None)
            gs=np.clip(self._correlation(actual_grad[:,None].astype(float),gradient[:,kept,None])[:,0],0,None)
            scores=np.clip(color*.55+ls*.25+gs*.20,0,1)
        if _indices is None:return scores
        # Keep original row indices so callers can use the same score layout.
        complete=np.zeros(len(self.entries));complete[_indices]=scores
        return complete

    def match(self,frame,box,*,mask=IconMask(),attribute=None,roster=None,_prepared=None):
        if type(frame) is not np.ndarray or frame.dtype!=np.uint8 or not _inside(box,frame.shape):
            raise BatchStopped('character_frame_unknown')
        if _prepared is None:_prepared=dict(frame=frame)
        if type(_prepared) is not dict or _prepared.get('frame') is not frame:
            raise BatchStopped('character_frame_unknown')
        eligible=np.array([i for i,e in enumerate(self.entries)
            if attribute is None or e['attribute'] is None or e['attribute']==attribute],dtype=int)
        roster_set={canonical_id(x) for x in roster} if roster else set()
        if roster_set:

            # The team pages only show the run's joined characters, so both
            # stages stay inside that set. A catalog near-neighbour outside
            # the run previously took the top slot whenever its coarse lead was
            # >=.08 and pushed the true card's rival margin under RIVAL_MARGIN
            # (2026-11-01 21:46:22, borrowed 1215 vs off-roster 1387 at .0445).
            # An empty intersection keeps the catalog order: an unknown or
            # foreign roster degrades to the old behaviour instead of inventing
            # an identity.
            inside=np.array([i for i in eligible if self.entries[i]['character_id'] in roster_set],dtype=int)
            if len(inside):eligible=inside
        indices=eligible if len(eligible)<len(self.entries) else None
        coarse=self._scores(frame,box,mask,12,_prepared=_prepared,_indices=indices)
        # Filtering preserves catalog order, so stable ties keep the original ranking.
        order=eligible[np.argsort(-coarse[eligible],kind='stable')]
        if len(order):
            cutoff=coarse[order[0]]*.5
            order=order[np.array([rank<64 or coarse[i]>=cutoff for rank,i in enumerate(order)])][:512]
        fine=self._scores(frame,box,mask,20,_prepared=_prepared,_indices=order);by_id={}
        for index in order:
            entry=self.entries[index];candidate=IconCandidate(entry['character_id'],entry['name'],entry['variant'],float(fine[index]),entry['icon_owner_id'],entry['unit_icon_id'])
            if candidate.character_id not in by_id or by_id[candidate.character_id].confidence<candidate.confidence:
                by_id[candidate.character_id]=candidate
        candidates=sorted(by_id.values(),key=lambda c:c.confidence,reverse=True)
        best=candidates[0] if candidates else None;rival=candidates[1].confidence if len(candidates)>1 else 0
        score=best.confidence if best else 0;margin=score-rival;trusted=best is not None and score>=self.confidence and margin>=self.margin
        return IconMatch(best.character_id if trusted else None,best.name if trusted else None,best.variant if trusted else None,
            score,rival,margin,trusted,tuple(candidates[:5]),best.unit_icon_id if trusted else None)

    def rank(self,frame,box,*,ids,mask=IconMask(),attribute=None,_prepared=None):
        """Best icon variant per requested character id; no roster or rival gates.

        Used by the opening page, where the visible roster is known in advance and
        identities are decided jointly by ``_maximum_assignment``.
        """
        if type(frame) is not np.ndarray or frame.dtype!=np.uint8 or not _inside(box,frame.shape):
            raise BatchStopped('character_frame_unknown')
        if _prepared is None:_prepared=dict(frame=frame)
        if type(_prepared) is not dict or _prepared.get('frame') is not frame:
            raise BatchStopped('character_frame_unknown')
        wanted=set(ids)
        if not wanted:return {}
        indices=np.array([index for index,entry in enumerate(self.entries) if entry['character_id'] in wanted],dtype=np.int64)
        if not len(indices):return {}
        indices=indices[np.array([attribute is None or self.entries[index]['attribute'] is None
            or self.entries[index]['attribute']==attribute for index in indices],dtype=bool)]
        if not len(indices):return {}
        fine=self._scores(frame,box,mask,20,_prepared=_prepared,_indices=indices)
        best={}
        for index in indices:
            entry=self.entries[index];candidate=IconCandidate(entry['character_id'],entry['name'],entry['variant'],
                float(fine[index]),entry['icon_owner_id'],entry['unit_icon_id'])
            if candidate.character_id not in best or best[candidate.character_id].confidence<candidate.confidence:
                best[candidate.character_id]=candidate
        return best

    def refine(self,frame,box,initial,*,fallback=None,extra=(),_prepared=None,**kwargs):
        if _prepared is None:_prepared=dict(frame=frame)
        if type(_prepared) is not dict or _prepared.get('frame') is not frame:
            raise BatchStopped('character_frame_unknown')
        if initial.trusted and fallback is None and not extra:return initial
        # Rivals across all crops compete under the same confidence floors.
        rects=list(extra)
        if fallback is not None:rects.append(fallback)
        if not initial.trusted:
            for x,y,w,h in (box,) + ((fallback,) if fallback is not None else ()):
                radius=max(1,min(3,int(_round(w/90))))
                deltas=tuple(dict.fromkeys((-radius,-1,1,radius)))
                for d in deltas:rects.extend(((x+d,y+d,w-2*d,h-2*d),(x+d,y,w,h),(x,y+d,w,h)))
        by_id={}
        for result in (initial,*(self.match(frame,r,_prepared=_prepared,**kwargs) for r in dict.fromkeys(rects) if _inside(r,frame.shape))):
            for candidate in result.candidates:
                if candidate.character_id not in by_id or candidate.confidence>by_id[candidate.character_id].confidence:
                    by_id[candidate.character_id]=candidate
        candidates=sorted(by_id.values(),key=lambda c:c.confidence,reverse=True)
        if not candidates:return initial
        best=candidates[0];rival=candidates[1].confidence if len(candidates)>1 else 0
        if best.confidence<self.confidence or best.confidence-rival<self.margin:
            if not initial.trusted:return initial
            return IconMatch(None,None,None,best.confidence,rival,best.confidence-rival,False,tuple(candidates[:5]))
        return IconMatch(best.character_id,best.name,best.variant,best.confidence,rival,best.confidence-rival,True,tuple(candidates[:5]),best.unit_icon_id)


def card_attribute(frame,box):
    x,y,w,h=box;rx=x+int(w*.78);ry=y+int(h*.76);rw=max(8,int(w*.19));rh=max(8,int(h*.21))
    if not _inside((rx,ry,rw,rh),frame.shape):return None
    step=max(1,min(rw,rh)//16);rgb=frame[ry:ry+rh:step,rx:rx+rw:step,::-1].astype(np.float32)/255
    hsv=cv2.cvtColor(rgb,cv2.COLOR_RGB2HSV);hue=hsv[:,:,0]/360;saturation=hsv[:,:,1];value=hsv[:,:,2]
    accepted=(saturation>=.30)&(value>=.20)
    if accepted.mean()<.10:return None
    vx=np.sum(np.cos(hue[accepted]*2*np.pi)*saturation[accepted]);vy=np.sum(np.sin(hue[accepted]*2*np.pi)*saturation[accepted])
    observed=(math.atan2(vy,vx)/(2*np.pi))%1
    ranked=sorted(((key,1-min(abs(observed-h),1-abs(observed-h))/.5) for key,h in ATTRIBUTE_HUES.items()),key=lambda v:v[1],reverse=True)
    return ranked[0][0] if ranked[0][1]>=.72 and ranked[0][1]-ranked[1][1]>=.10 else None


def opening_marker(frame,box):
    x,y,w,h=box
    if w<16 or h<w*.42:return 0.
    cx=x+w*.83;cy=y+w*.20;radius=w*.26
    left=max(x,int(cx-radius),0);right=min(x+w,int(cx+radius)+1,frame.shape[1])
    top=max(y,int(cy-radius),0);bottom=min(y+h,int(cy+radius)+1,frame.shape[0])
    ys,xs=np.mgrid[top:bottom:2,left:right:2];distance=np.hypot(xs-cx,ys-cy)
    rgb=frame[top:bottom:2,left:right:2,::-1].astype(float);r,g,b=rgb[:,:,0],rgb[:,:,1],rgb[:,:,2]
    inner=distance<=w*.16;outer=(distance>=w*.205)&(distance<=radius)
    if inner.sum()<24 or outer.sum()<24:return 0.
    luminance=(r*299+g*587+b*114)/1000
    white=(rgb.min(axis=2)>=185)&((rgb.max(axis=2)-rgb.min(axis=2))<=55)
    blue=(b>=105)&(b-r>=18)&(b-g>=6)
    return float(_normal(luminance[inner].mean()-luminance[outer].mean(),45,100)*.45+
        _normal(white[inner].mean()-white[outer].mean(),.30,.70)*.45+_normal(blue[inner].mean(),.005,.04)*.10)


def battle_marker(frame,box):
    x,y,w,h=box;rx=x+int(_round(w*.64));ry=y+int(_round(h*.02));rw=max(1,int(_round(w*.40)));rh=max(1,int(_round(h*.46)))
    rgb=frame[ry:min(ry+rh,frame.shape[0]):3,rx:min(rx+rw,frame.shape[1]):3,::-1].astype(int)
    if not rgb.size:return 0.
    r,g,b=rgb[:,:,0],rgb[:,:,1],rgb[:,:,2]
    yellow=(r>175)&(g>125)&(b<165)&(r-b>55)
    white=(rgb.min(axis=2)>215)&((rgb.max(axis=2)-rgb.min(axis=2))<28)
    return float(min(_normal(yellow.mean(),.018,.070),_normal(white.mean(),.025,.120)))


def _content(frame):
    # Exactly the three-channel range and mean test without converting every
    # pixel to floating point. Widen the sum to hold 3 * 255.
    if frame.dtype != np.uint8 or frame.ndim != 3 or frame.shape[2] != 3:
        rgb = frame.astype(np.int16)
        return ((rgb.max(axis=2)-rgb.min(axis=2)) >= 18) | (rgb.mean(axis=2) <= 224)
    b, g, r = cv2.split(frame)
    spread = np.maximum(np.maximum(b, g), r) - np.minimum(np.minimum(b, g), r)
    return (spread >= 18) | (np.add(b, g, dtype=np.uint16) + r <= 3 * 224)


def _edge_scores(frame, content, positions, bands, *, horizontal=False, trailing=False):
    """Evaluate the same border samples for every possible snap position at once."""
    if not horizontal:
        frame, content = frame.swapaxes(0, 1), content.T
    positions = np.asarray(positions, dtype=np.intp)
    valid = (positions >= 1) & (positions + 2 < frame.shape[0])
    pos = np.where(valid, positions, 2)[:, None]
    outer, inner = (pos+1, pos-2) if trailing else (pos-1, pos+2)
    scores = []
    for left, right in bands:
        points = np.arange(max(0, left+10), min(frame.shape[1], right-10), 3)
        if not points.size:
            continue
        blank = ~content[outer, points]
        inside = frame[inner, points].astype(np.int16)
        delta = np.abs(inside - frame[outer, points]).sum(axis=2) / 765
        score = (blank & content[inner, points]) * .75 + delta * .25
        if horizontal:
            b, g, r = inside.transpose(2, 0, 1)
            score += (blank & (r >= 90) & (r-g >= 10) & (r-b >= 8)) * 1.25
        scores.append(score.mean(axis=1))
    if not scores:
        return np.zeros(len(positions))
    return np.where(valid, np.sort(scores, axis=0)[-2:].mean(axis=0), 0.)


def _row_alignments(active, tops, vy, vh, size):
    """Longest run in any sampled column, normalized by the visible row count."""
    rows = np.maximum(vy, tops)[:, None] + 8 + np.arange(0, size-16, 3)
    valid = rows < np.minimum(vy+vh, tops+size)[:, None] - 8
    if not rows.size or not active.shape[1]:
        return np.zeros(len(tops))
    flags = valid[:, :, None] & active[np.where(valid, rows, 0)]
    steps = np.arange(1, rows.shape[1]+1)[None, :, None]
    # Subtracting the latest inactive index gives the current run length.
    runs = steps - np.maximum.accumulate(np.where(flags, 0, steps), axis=1)
    return runs.max(axis=(1, 2)) / np.maximum(1, valid.sum(axis=1))


def _bands(values,origin,size):
    smooth=np.convolve(values,np.ones(3)/3,mode='same')
    baseline=np.quantile(smooth,.1,method='nearest');peak=np.quantile(smooth,.9,method='nearest')
    if peak-baseline<.06:return []
    active=smooth>=baseline+(peak-baseline)*.45;gap=max(1,int(_round(size*.035)))
    start=None
    for i in range(len(active)):
        if not active[i] and start is None:start=i
        if active[i] and start is not None:
            if start>0 and i-start<=gap:active[start:i]=True
            start=None
    change=np.diff(np.r_[False,active,False].astype(int))
    return [(origin+int(a),origin+int(z)) for a,z in zip(np.flatnonzero(change==1),np.flatnonzero(change==-1)) if z-a>=int(_round(size*.48))]


def _presence(content,box,viewport):
    x,y,w,h=box;vx,vy,vw,vh=viewport
    left=max(x+8,vx);right=min(x+w-8,vx+vw);top=max(y+8,vy);bottom=min(y+h-8,vy+vh)
    values=content[top:bottom:6,left:right:6]
    return float(values.mean()) if values.size else 0.


def detect_grid(frame,viewport,*,card_size=130,pitch=141,row_pitch=141,max_columns=8):
    """Projection bands, pitch recovery, clipped rows and edge snapping from upstream."""
    vx,vy,vw,vh=viewport;content=_content(frame);window=min(vh,card_size)
    cumulative=np.pad(np.cumsum(content[vy:vy+vh,vx:vx+vw],axis=0,dtype=np.int32),((1,0),(0,0)))
    projection=(cumulative[window:]-cumulative[:-window]).max(axis=0)/window
    measured=_bands(projection,vx,card_size)
    usable=[band for band in measured if card_size*.48<=band[1]-band[0]<=card_size*1.25]
    if not usable:return ()
    centers=[(a+z)//2 for a,z in usable];samples=[b-a for a,b in zip(centers,centers[1:]) if pitch*.82<=b-a<=pitch*1.18]
    actual_pitch=int(np.median(samples)) if samples else pitch
    columns=[];center=centers[0]
    while len(columns)<max_columns and center-card_size//2<vx+vw:
        nearest=min(centers,key=lambda c:abs(c-center));chosen=nearest if abs(nearest-center)<=actual_pitch*.08 else center
        if chosen-card_size//2>=vx and chosen+card_size//2<=vx+vw:columns.append((chosen-card_size//2,chosen-card_size//2+card_size))
        center+=actual_pitch
    if len(columns)<2:return ()
    support=usable or columns
    scores=np.stack([content[vy:vy+vh,a+2:z-2:2].mean(axis=1) for a,z in support])
    rows=_bands(np.sort(scores,axis=0)[-2:].mean(axis=0),vy,card_size)
    if not rows and viewport == VIEWPORTS['boss'] and len(usable) == len(columns) == max_columns:
        # Two nearly solid columns can saturate the peak projection on a clipped
        # boss grid. Confirm the row boundaries across the measured columns.
        rows = _bands(np.median(scores, axis=0), vy, card_size)
    normalized=[]
    for a,z in rows:
        if z-a>card_size*1.25:continue
        if a<=vy+card_size*.08 and z-a<card_size*.88:start=z-card_size

        # Selection shading can hide the top of a clipped row from the projection.
        elif z>=vy+vh-card_size*.08 and z-a<card_size*.88:start=normalized[-1]+row_pitch if normalized else a
        else:start=(a+z)//2-card_size//2
        if normalized and normalized[-1]+card_size>start+2:start=normalized[-1]+row_pitch
        if any(_presence(content,(x,start,card_size,card_size),viewport)>=.055 for x,_ in columns):normalized.append(start)
    if not normalized:return ()
    for start in (normalized[0]-row_pitch,normalized[-1]+row_pitch):
        visible=min(start+card_size,vy+vh)-max(start,vy)
        if visible>=card_size*.68 and all(abs(start-old)>=card_size-2 for old in normalized):
            if any(_presence(content,(x,start,card_size,card_size),viewport)>=.055 for x,_ in columns):normalized.append(start)
    row_bands = [(max(y, vy), min(y+card_size, vy+vh)) for y in sorted(normalized)]
    snapped_columns = []
    for left, _ in columns:
        candidates = np.arange(max(vx, left-13), min(vx+vw-card_size, left+13)+1)
        scores = _edge_scores(frame, content, candidates, row_bands)
        best = int(candidates[scores.argmax()]) if scores.size and scores.max() >= .05 else left
        snapped_columns.append((best+2, best+2+card_size))

    active = np.column_stack([content[:, left+8:right-8:6].mean(axis=1) >= .35
                              for left, right in snapped_columns])
    boxes = []
    for start in sorted(normalized):
        trailing = start < vy
        expected = start + card_size if trailing else start
        low, high = (2, frame.shape[0]-2) if trailing else (1, frame.shape[0]-3)
        candidates = np.arange(max(low, expected-39), min(high, expected+39)+1)
        scores = _edge_scores(frame, content, candidates, snapped_columns,
                              horizontal=True, trailing=trailing)
        tops = candidates - card_size if trailing else candidates
        scores += _row_alignments(active, tops, vy, vh, card_size) * 2
        # argmax keeps the first winning position just like max(range, key=...).
        best = int(candidates[scores.argmax()]) if scores.size and scores.max() >= .05 else expected
        top = best + 1 - card_size if trailing else best + 2
        for left,_ in snapped_columns:
            rect=(int(left),int(top),card_size,card_size)
            visible=min(top+card_size,vy+vh)-max(top,vy)
            if visible<card_size*.68 or not _inside(rect,frame.shape):continue
            if _presence(content,rect,viewport)>=.055:boxes.append(rect)

    # Never identify the same geometry twice, nor overlapping full rows.
    return tuple(dict.fromkeys(boxes))


def _battle_thumb_edge(r,g,b,thumb,bands):
    """Contact with the actual rail, excluding the pale margins in the crop."""
    if len(bands)!=1:return None
    # The 333-pixel crop includes about eight pixels of background at each
    # end. On a short list the same margin can be over 10% of the travel.
    grey=((b>130)&(b-r>=7)&(b-r<45)&(g-r>=0)&(g-r<24)&(r>=95)&(r<=200)).mean(axis=1)>=.21
    track=np.flatnonzero(thumb|grey)
    start,end=int(track[0]),int(track[-1])+1
    if not (6<=start<=10 and 5<=len(thumb)-end<=9 and len(track)==end-start):return None
    first,last=bands[0]
    at_top,at_bottom=first-start<=1,end-last<=1
    if at_top and at_bottom:return 'both'
    if at_top:return 'top'
    if at_bottom:return 'bottom'
    return None


def scrollbar(frame,page,*,include_geometry=False,effective=False):
    reference=(1825,290,28,562) if page=='opening' else (1825,377,28,349) if page=='boss' else (1825,235,28,500)
    x,y,w,h=(round(v*2/3) for v in reference)
    if page=='roster':
        # The run-status modal has its own track below the role filter row.
        x,y,w,h=1212,220,12,348
    rgb=frame[y:y+h,x:x+w,::-1].astype(int);r,g,b=rgb[:,:,0],rgb[:,:,1],rgb[:,:,2]
    rows=((b>=140)&(b-r>=45)&(g-r>=15)).mean(axis=1)>=.25
    change=np.diff(np.r_[False,rows,False].astype(int));bands=list(zip(np.flatnonzero(change==1),np.flatnonzero(change==-1)))
    geometry=dict(absolute_top=None) if include_geometry else {}
    if page=='battle' and effective:
        geometry['formation_edge']=_battle_thumb_edge(r,g,b,rows,bands)
    if not bands:return dict(visible=False,position=None,can_scroll=None,**geometry)
    first,last=max(bands,key=lambda v:v[1]-v[0]);length=int(last-first)
    if length>=h*.92:return dict(visible=True,position=None,can_scroll=False,**geometry)
    if page=='roster':
        geometry.update(track='status_roster',edge='top' if first<=1 else 'bottom' if last>=h-1 else None)
    if include_geometry:geometry['absolute_top']=int(y+first)
    return dict(visible=True,position=float(first/max(1,h-length)),can_scroll=True,**geometry)

FORMATION_SLOTS=8*2


def formation_complete(observation):
    """One formation screen already contains the whole battle/boss list.

    A 1280x720 formation grid shows 8 columns by 2 rows (16 cards). A view that
    starts on the grid's top row and recognizes fewer cards cannot hide another
    identity above or below, so no swipe could reveal new content.
    """
    if observation.get('page') not in ('battle','boss') or observation.get('members_only'):return False
    cards=observation.get('cards') or ()
    if not 0<len(cards)<FORMATION_SLOTS:return False
    boxes=[card.get('box') for card in cards]
    if any(type(box) is not list or len(box)!=4 for box in boxes):return False
    top=min(box[1] for box in boxes)
    return abs(top-(VIEWPORTS[observation['page']][1]+9))<=6


def _blue(frame,box,*,gold=False):
    x,y,w,h=box;rgb=frame[y:y+h:3,x:x+w:3,::-1].astype(int)
    if not rgb.size:return 0.
    r,g,b=rgb[:,:,0],rgb[:,:,1],rgb[:,:,2]
    return float(((r>170)&(g>110)&(b<150)&(r-b>50)).mean()) if gold else float(((b>=95)&(b-r>=10)&(g-r>=4)).mean())


def _filter_rects(page):
    top,height=(280,66) if page=='boss' else (140,80)
    edge=lambda value:math.floor(value*2/3+.5)
    return tuple((edge(x),edge(top),edge(x+w)-edge(x),edge(top+height)-edge(top)) for x,w in _FILTER_X_BOUNDS)


def _filter_blue(frame,box):
    # Pinned upstream filter colors exclude disabled gray-blue controls.
    x,y,w,h=box;bgr=frame[y:y+h:4,x:x+w:4].astype(int)
    if not bgr.size:return 0.
    b,g,r=bgr[:,:,0],bgr[:,:,1],bgr[:,:,2]
    return float(((b>=120)&(b-r>=24)&(g-r>=8)).mean())


def _selected_filter(frame,page):
    boxes=_filter_rects(page) if page in ('battle','boss') else FILTER_RECTS
    if page=='roster' or not all(_inside(box,frame.shape) for box in boxes):return None
    coverage=_filter_blue if page in ('battle','boss') else _blue
    selected=[name for name,box in zip(FILTERS,boxes) if coverage(frame,box)>=.35]
    return selected[0] if len(selected)==1 else None


def card_presence(frame,box):
    x,y,w,h=box;pixels=frame[max(0,y+8):min(frame.shape[0],y+h-8):6,max(0,x+8):min(frame.shape[1],x+w-8):6].astype(float)
    return float((((pixels.max(axis=2)-pixels.min(axis=2))>=28)&(pixels.mean(axis=2)<248)).mean()) if pixels.size else 0.


def member_slots(frame,*,refine=True):
    """Upstream fixed current-member strip refinement, including a lone member."""
    expected=[(int(_round(x*2/3)),int(_round(811*2/3)),130,130) for x in (95,314,532,750,969)]
    if not refine:return tuple(box for box in expected if card_presence(frame,box)>=.055)
    offsets = np.arange(-23, 24)
    edge_offset = 3

    def evidence(outside_x, outside_y, inside_x, inside_y):
        outside = frame[outside_y, outside_x].min(axis=-1).astype(np.int16)
        inside = frame[inside_y, inside_x].min(axis=-1).astype(np.int16)
        return np.where(outside >= 215, np.maximum(0, outside - inside), 0)

    lefts = np.array([box[0] for box in expected])
    _, top, width, height = expected[0]
    x = lefts[:, None] + _round(width * (.06 + np.arange(1, 7) * .12))
    bottoms = (top + height + offsets)[:, None, None]
    strengths = evidence(x, bottoms + edge_offset, x, bottoms - edge_offset).mean(axis=2)
    bottom_scores = np.sort(strengths, axis=1)[:, -2:].mean(axis=1) - abs(offsets) * .10
    bottom = int(bottoms[np.argmax(bottom_scores), 0, 0])
    widths = np.arange(width - 7, width + 8)
    sample_y = bottom - widths[:, None] + _round(widths[:, None] * (.25 + np.arange(7) / 12))
    sample_y = sample_y[:, None, :]
    refined = []
    for box in expected:
        left = box[0] + offsets[None, :, None]
        right = left + widths[:, None, None]
        ls = evidence(left - edge_offset, sample_y, left + edge_offset, sample_y).sum(axis=2)
        rs = evidence(right + edge_offset, sample_y, right - edge_offset, sample_y).sum(axis=2)
        scores = np.minimum(ls, rs) / 7 - abs(widths[:, None] - width) * .15 - abs(offsets) * .04
        # First maximum in width/left order matches the scalar search's strict >.
        wi, xi = np.unravel_index(np.argmax(scores), scores.shape)
        if scores[wi, xi] > 25:
            size = int(widths[wi])
            refined.append((box[0] + int(offsets[xi]), bottom - size, size, size))
        else:
            refined.append(box)
    if any(a[0]+a[2]>z[0] for a,z in zip(refined,refined[1:])):refined=expected
    return tuple(box for box in refined if card_presence(frame,box)>=.055)


def boss_team_index(frame):
    scores=[]
    for x in (98,334,571):
        left,top,width,height=(int(_round(v*2/3)) for v in (x+20,158,155,42))
        rgb=frame[top:top+height:3,left:left+width:3,::-1].astype(int);r,g,b=rgb[:,:,0],rgb[:,:,1],rgb[:,:,2]
        gold=(r>=190)&(g>=140)&(b<150)&(r-b>=60)
        white=(rgb.min(axis=2)>=190)&((rgb.max(axis=2)-rgb.min(axis=2))<45)
        scores.append((float(gold.mean()),float(white.mean())))
    selected=[i for i,scores in enumerate(scores) if scores[0]>=.30]
    if len(selected)!=1 or any(scores[i][1]<.40 for i in range(3) if i!=selected[0]):return None
    return selected[0]+1


def _unknown_visual_fingerprint(frame,boxes):
    """Pinned LabyrinthBattleTeamRecognition.kt:93-120 portrait-interior FNV key.



    BGR input becomes quantized RGB; only unknown visual identity uses this key.

    Full crop SHA remains diagnostic evidence, never a stability requirement.

    """
    value=14695981039346656037

    def mix(number):
        nonlocal value
        value=((value^number)*1099511628211)&((1<<64)-1)
    mix(len(boxes))
    for index,(x,y,w,h) in enumerate(boxes):
        mix(index)
        for yr in (35,50,65):
            for xr in (25,40,52):
                px=min(frame.shape[1]-1,max(0,x+w*xr//100))
                py=min(frame.shape[0]-1,max(0,y+h*yr//100))
                blue,green,red=(int(v) for v in frame[py,px])
                mix(((red>>3)<<10)|((green>>3)<<5)|(blue>>3))
    return value if value<(1<<63) else value-(1<<64)


def _maximum_assignment(weights):
    """Maximum-total one-to-one assignment for a rectangular weight matrix.

    ``weights`` is a list of rows (cards), each with one score per candidate id.
    Returns the column index chosen for every row, or ``None`` when the row is
    left unmatched (more cards than ids, or padding).  Rows and columns are never
    reused.  Hungarian (Kuhn-Munkres) with zero padding; not a heuristic.
    """
    rows=len(weights)
    if not rows:return []
    cols=max((len(row) for row in weights),default=0)
    if not cols:return [None]*rows
    size=max(rows,cols);peak=max((max(row) if row else 0. for row in weights),default=0.)
    cost=[[0.]*size for _ in range(size)]
    for r,row in enumerate(weights):
        for c,value in enumerate(row):
            number=float(value)
            if not math.isfinite(number):raise BatchStopped('character_expected_roster_unknown')
            cost[r][c]=peak-min(peak,number)
    u=[0.]*(size+1);v=[0.]*(size+1);p=[0]*(size+1);way=[0]*(size+1)
    for i in range(1,size+1):
        p[0]=i;j0=0
        minv=[float('inf')]*(size+1);used=[False]*(size+1)
        while True:
            used[j0]=True;i0=p[j0];delta=float('inf');j1=0
            for j in range(1,size+1):
                if used[j]:continue
                current=cost[i0-1][j-1]-u[i0]-v[j]
                if current<minv[j]:minv[j]=current;way[j]=j0
                if minv[j]<delta:delta=minv[j];j1=j
            for j in range(size+1):
                if used[j]:u[p[j]]+=delta;v[j]-=delta
                else:minv[j]-=delta
            j0=j1
            if p[j0]==0:break
        while True:
            j1=way[j0];p[j0]=p[j1];j0=j1
            if j0==0:break
    result=[None]*rows
    for j in range(1,size+1):
        row=p[j]
        if row<=rows and j<=cols:result[row-1]=j-1
    return result


def _viewport_signature(frame,*,page,cards,members,boxes,current_filter,count,scroll):

    def facts(card):
        candidates=sorted({(c['character_id'],c['variant']) for c in card.get('candidates',())}) if not card['trusted'] else []
        return (card.get('slot_id'),card['box'],card.get('character_id'),card.get('name'),card.get('variant'),
            card.get('attribute'),card['selected'],card['trusted'],candidates)
    value=dict(page=page,boxes=[list(b) for b in boxes],filter=current_filter,count=count,
        scrollbar=scroll,cards=[facts(c) for c in cards],members=[facts(c) for c in members],
        unknown_visual=_unknown_visual_fingerprint(frame,[c['box'] for c in cards if not c['trusted']]))
    return hashlib.sha256(json.dumps(value,sort_keys=True).encode()).hexdigest()


class CharacterRecognizer:
    """Per-owner state; no identity cache crosses page, filter or scroll changes."""

    def __init__(self,*,matcher=None,stopped=lambda:False):
        self.matcher=matcher or IconMatcher();self.stopped=stopped;self.previous={};self.pending={};self.revision=0
        self.opening_toggle=None
        self._card_matches = {}

    def reward_offers(self,frame,slot=None,*,name_words=None):
        from .rewards import role_offer_from_words,reward_name_key,reward_name_family
        from .roles import load_optimizer
        optimizer=load_optimizer()
        names={entry['character_id']:entry['name'] for entry in load_character_pack()[0]}
        # Read all offers for strategy; guard only the selected current portrait.
        if slot is not None and (type(slot) is not int or slot not in (0,1,2)):
            raise BatchStopped('role_reward_profile_unknown')
        cards=[];prepared=dict(frame=frame)
        for index,x in enumerate((195,566,935)):
            if slot is not None and index!=slot:continue
            if self.stopped():raise BatchStopped('stopped')
            offer=None
            # None means OCR has no completed result; an empty row is a completed miss.
            if name_words is not None:
                words=name_words.get(index)
                if words is None:
                    cards.append(dict(slot=index,character_id=None,name=None,trusted=False,ocr_state='pending'))
                    continue
                try:offer=role_offer_from_words(index,words,optimizer)
                except BatchStopped:pass
            def named_card():
                return dict(slot=index,character_id=offer.character_id,name=''.join(w['text'] for w in offer.words),
                    trusted=True,name_native=list(offer.words),identity_source='maa_name',ocr_state='completed')
            display=names.get(offer.character_id,'') if offer else ''
            has_outfits=offer and reward_name_family(display)==reward_name_key(display) and any(
                key!=offer.character_id and reward_name_family(name)==reward_name_family(display)
                for key,name in names.items())
            if offer and not has_outfits:
                cards.append(named_card());continue
            box=(x,245,148,148);mask=IconMask(right=True,bottom_left=True)
            attribute=card_attribute(frame,box)
            match=self.matcher.match(frame,box,mask=mask,attribute=attribute,_prepared=prepared)
            if not match.trusted:match=self.matcher.refine(frame,box,match,mask=mask,attribute=attribute,_prepared=prepared)
            if offer and match.character_id==offer.character_id:
                cards.append(named_card())
            else:cards.append(dict(slot=index,**asdict(match),identity_source='portrait',ocr_state='completed' if name_words is not None else 'not_requested'))
        return dict(page='reward',cards=cards)

    def _scanned_cards(self,frame,boxes,slots,old,scroll,page,viewport,roster,prepared):
        cards=[]
        for box in boxes:
            if self.stopped():raise BatchStopped('stopped')
            x,y,w,h=box;vx,vy,vw,vh=viewport
            clipped_top=max(0,vy-y);visible=min(y+h,vy+vh)-max(y,vy)
            selected=opening_marker(frame,box)>=.72 if page=='opening' else battle_marker(frame,box)>=.45
            icon=(x+6,y+6,w-14,w-14)
            attribute=card_attribute(frame,box) if (page in ('battle','boss') or not selected) and (visible==h or page in ('battle','boss') and y+h<=vy+vh) else None
            if page=='opening':
                # Opening cards carry the borrow badge in the top-right quadrant
                # even while unselected; the name plate and badges sit outside the
                # sampler band, so the top-left/bottom-left masks are not needed.
                mask=IconMask(right=True,top_right=True,bottom_band=selected,
                    min_y=min(1,clipped_top/h),max_y=min(1,visible/h) if visible<h else 1)
            else:
                mask=IconMask(right=True,top_left=True,bottom_left=True)
            # Memoize only the pure icon calculation from the preceding grid.
            # Both crops are inset by >=3 px, and refine expands by at most 3.
            # Hash the entire square, including the borders used by gradients.
            key = match = None
            if 'grid_scope' in prepared and w >= 32 and _inside((x,y,w,w),frame.shape):
                key = (prepared['grid_scope'], box, attribute, hashlib.sha256(frame[y:y+w,x:x+w].tobytes()).digest())
                match = prepared['previous_matches'].get(key)
            if match is None:
                match=self.matcher.match(frame,icon,mask=mask,attribute=attribute,roster=roster,_prepared=prepared)
                if page!='opening':
                    # Thin borders expose a larger portrait; both crops' rivals must compete.
                    match=self.matcher.refine(frame,icon,match,fallback=(x+3,y+3,w-6,w-6),
                        mask=mask,attribute=attribute,roster=roster,_prepared=prepared)
            if key is not None:
                self._card_matches[key] = match
            item=dict(slot_id=slots[box],box=list(box),icon_box=list(icon),attribute=attribute,selected=selected,**asdict(match))
            item['candidates']=[asdict(candidate) for candidate in match.candidates]
            cached=old.get(slots[box])
            if page=='opening' and selected:
                if cached and cached['trusted']:
                    for key in ('character_id','name','variant','confidence','rival_confidence','rival_margin','trusted','candidates','unit_icon_id'):
                        item[key]=cached[key]
                elif visible<h:
                    # Shading and clipping cannot establish a new portrait identity.
                    item.update(character_id=None,name=None,variant=None,unit_icon_id=None,trusted=False)
            cards.append(item)
        return cards

    def _expected_cards(self,frame,boxes,slots,old,scroll,expected_roster):
        """Opening page with a known roster: joint one-to-one identity assignment.

        Every visible card is scored against every roster id; the assignment that
        maximises total correlation gives one identity per card.  A card still
        needs the original confidence and rival-margin floors, so an unmatched or
        low-quality card stays unknown instead of acquiring an arbitrary roster id.

        The local rival margin counts every roster id, including ids that the
        assignment already gave to a trusted card.  After the first pass, an
        unresolved card is re-checked against the ids that are still unclaimed
        (one round at a time, until no further card qualifies).  The original
        confidence floor still applies, so this elimination only confirms a card
        when its own evidence is real and every id that outscored it belongs to a
        card the first pass already trusted.
        """
        viewport=VIEWPORTS['opening'];prepared=dict(frame=frame);records=[]
        for box in boxes:
            if self.stopped():raise BatchStopped('stopped')
            x,y,w,h=box;vx,vy,vw,vh=viewport
            clipped_top=max(0,vy-y);visible=min(y+h,vy+vh)-max(y,vy)
            selected=opening_marker(frame,box)>=.72
            icon=(x+6,y+6,w-14,w-14)
            attribute=card_attribute(frame,box) if not selected and visible==h else None
            mask=IconMask(right=True,top_right=True,bottom_band=selected,
                min_y=min(1,clipped_top/h),max_y=min(1,visible/h) if visible<h else 1)
            ranks=self.matcher.rank(frame,icon,ids=expected_roster,mask=mask,attribute=attribute,_prepared=prepared)
            records.append(dict(box=box,icon=icon,attribute=attribute,selected=selected,visible=visible,ranks=ranks))
        matrix=[[float(records[index]['ranks'].get(unit).confidence)
                 if unit in records[index]['ranks'] else 0.0 for unit in expected_roster]
                for index in range(len(records))]
        assignment=_maximum_assignment(matrix)
        cards=[];chosen_cards=[]
        for index,record in enumerate(records):
            if self.stopped():raise BatchStopped('stopped')
            box=record['box'];ranks=record['ranks']
            candidates=tuple(sorted(ranks.values(),key=lambda candidate:candidate.confidence,reverse=True)[:5])
            column=assignment[index] if index<len(assignment) else None
            chosen=ranks.get(expected_roster[column]) if column is not None and 0<=column<len(expected_roster) else None
            chosen_cards.append(chosen)
            if chosen is not None:
                rival=max((candidate.confidence for unit,candidate in ranks.items()
                    if unit!=chosen.character_id),default=0.0)
                margin=chosen.confidence-rival
                trusted=chosen.confidence>=CONFIDENCE and margin>=RIVAL_MARGIN
                match=IconMatch(chosen.character_id if trusted else None,chosen.name if trusted else None,
                    chosen.variant if trusted else None,chosen.confidence,rival,margin,trusted,
                    candidates,chosen.unit_icon_id if trusted else None)
            else:
                match=IconMatch(None,None,None,0.0,0.0,0.0,False,candidates)
            item=dict(slot_id=slots[box],box=list(box),icon_box=list(record['icon']),attribute=record['attribute'],
                selected=record['selected'],**asdict(match))
            item['candidates']=[asdict(candidate) for candidate in match.candidates]
            cached=old.get(slots[box])
            if record['selected']:
                if cached and cached['trusted']:
                    for key in ('character_id','name','variant','confidence','rival_confidence','rival_margin','trusted','candidates','unit_icon_id'):
                        item[key]=cached[key]
                elif record['visible']<record['box'][3]:
                    # Shading and clipping cannot establish a new portrait identity.
                    item.update(character_id=None,name=None,variant=None,unit_icon_id=None,trusted=False)
                    chosen_cards[-1]=None
            cards.append(item)
        # Bounded elimination: only ids claimed by an already trusted card leave
        # the rival pool.  A round uses the trusted set from its start, so the
        # result does not depend on the order cards happen to be scanned.
        trusted_ids={card['character_id'] for card in cards if card['trusted'] and card['character_id']}
        while True:
            promoted=[]
            for index,card in enumerate(cards):
                chosen=chosen_cards[index]
                if card['trusted'] or chosen is None:continue
                rival=max((records[index]['ranks'][unit].confidence for unit in expected_roster
                    if unit!=chosen.character_id and unit not in trusted_ids
                    and unit in records[index]['ranks']),default=0.0)
                margin=chosen.confidence-rival
                if chosen.confidence>=CONFIDENCE and margin>=RIVAL_MARGIN:
                    promoted.append((card,chosen,rival,margin))
            if not promoted:break
            for card,chosen,rival,margin in promoted:
                card.update(character_id=chosen.character_id,name=chosen.name,variant=chosen.variant,
                    confidence=chosen.confidence,rival_confidence=rival,rival_margin=margin,
                    trusted=True,unit_icon_id=chosen.unit_icon_id,elimination=True,
                    local_rival_margin=card['rival_margin'])
                trusted_ids.add(chosen.character_id)
        return cards

    def recognize(self,frame,page,*,roster=None,expected_roster=None,current_filter=None,observed_count=None,members_only=False):
        if self.stopped():raise BatchStopped('stopped')
        if members_only and page not in ('battle','boss'):raise ValueError('member_read_page_required')
        if expected_roster is not None:
            if (page!='opening' or type(expected_roster) not in (tuple,list) or not expected_roster
                    or len(expected_roster)>40
                    or any(type(value) is not str or re.fullmatch(r'[0-9]{4,6}',value) is None for value in expected_roster)
                    or len(set(expected_roster))!=len(expected_roster)):
                raise BatchStopped('character_expected_roster_unknown')
            expected_roster=tuple(expected_roster)
        viewport=VIEWPORTS[page];boxes=() if members_only else detect_grid(frame,viewport,card_size=120 if page=='roster' else 130,
            pitch=131 if page=='roster' else 141,row_pitch=131 if page=='roster' else 141 if page=='opening' else 145)
        boxes=tuple(box for box in boxes if card_presence(frame,box)>=.055)
        row_keys=sorted(set(box[1] for box in boxes));column_keys=sorted(set(box[0] for box in boxes))
        slots={box:f'available_row_{row_keys.index(box[1])+1}_{column_keys.index(box[0])+1}' for box in boxes}
        current_filter=current_filter or _selected_filter(frame,page)
        if page=='battle' and current_filter=='EFFECTIVE_EFFECT':
            scroll=scrollbar(frame,page,effective=True)
        else:
            scroll=scrollbar(frame,page)
        cards=[];prepared=dict(frame=frame)
        tab=boss_team_index(frame) if page=='boss' else None
        previous_matches, self._card_matches = self._card_matches, {}
        if (page in ('battle','boss') and boxes and type(self.matcher) is IconMatcher
                and isinstance(roster, (list,tuple)) and roster and all(type(r) is str for r in roster)
                and type(frame) is np.ndarray and frame.dtype == np.uint8 and frame.shape == (720,1280,3)):
            # Selection, collisions, current members and input guards always run on the new frame.
            prepared['previous_matches'] = previous_matches
            prepared['grid_scope'] = (page, tab, current_filter, scroll['position'], tuple(roster), boxes,
                                      self.matcher, self.matcher.confidence, self.matcher.margin)
        previous=self.previous.get(page)
        same_view=bool(previous and previous['filter']==current_filter and {card['slot_id'] for card in previous['cards']}==set(slots.values())
            and (previous['scrollbar']['position'] is None and scroll['position'] is None or
                previous['scrollbar']['position'] is not None and scroll['position'] is not None
                and abs(previous['scrollbar']['position']-scroll['position'])<=.02))
        old={card['slot_id']:card for card in previous['cards']} if same_view else {}
        if expected_roster is not None:
            cards=self._expected_cards(frame,boxes,slots,old,scroll,expected_roster)
        else:
            cards=self._scanned_cards(frame,boxes,slots,old,scroll,page,viewport,roster,prepared)

        if page=='opening' and self.opening_toggle is not None:
            before,role,count=self.opening_toggle
            position=scroll['position']
            prior_position=before['scrollbar']['position']
            if (current_filter!=before['filter'] or (position is None)!=(prior_position is None)
                    or position is not None and abs(position-prior_position)>.02):
                self.opening_toggle=None
            elif observed_count==count+1:
                prior={tuple(card['box']):card for card in before['cards'] if card['trusted']}
                # Two unchanged neighbours bind the marked portrait to the pre-click grid.
                anchors=sum(1 for card in cards if not card['selected'] and card['trusted']
                    and prior.get(tuple(card['box']),{}).get('character_id')==card['character_id'])
                if anchors>=2:
                    for card in cards:
                        original=prior.get(tuple(card['box']))
                        if (card['selected'] and not card['trusted'] and original
                                and (original['character_id']==role or original['selected'])):
                            for key in ('character_id','name','variant','confidence','rival_confidence','rival_margin','trusted','candidates','unit_icon_id'):
                                card[key]=original[key]
        members=[]
        if page in ('battle','boss'):
            member_hints=member_slots(frame,refine=False)
            mask=IconMask(right=True,top_left=True)
            samples=[]
            for box in member_slots(frame):
                x,y,w,h=box;icon=(x+6,y+6,w-14,w-14)
                attribute=card_attribute(frame,box)
                match=self.matcher.match(frame,icon,mask=mask,attribute=attribute,roster=roster,_prepared=prepared)
                samples.append((box,icon,attribute,match))

            counts=Counter(match.character_id for _,_,_,match in samples if match.trusted)
            for box,icon,attribute,match in samples:
                # A collision defeats the first crop's confidence margin.
                if counts[match.character_id]>1:match=replace(match,trusted=False)
                # A narrow crop can confidently match the wrong portrait. Compare
                # the full face at both the detected border and the same fixed slot.
                x,y,w,_=box
                hx,hy,hw,_=next((b for b in member_hints if abs(b[0]-x)<w//2),box)
                match=self.matcher.refine(frame,icon,match,fallback=(hx+3,hy+3,hw-6,hw-6),
                    extra=((x+3,y+3,w-6,w-6),),mask=mask,attribute=attribute,roster=roster,_prepared=prepared)

                item=dict(box=list(box),icon_box=list(icon),selected=True,**asdict(match))
                item['candidates']=[asdict(candidate) for candidate in match.candidates];members.append(item)

        # Candidate collisions stay unknown; they do not invalidate independent
        # current members or acquire identities through the expected roster.
        duplicates={role for role,count in Counter(c['character_id'] for c in cards if c['trusted']).items() if count>1}
        self.last_collision = bool(duplicates)
        for card in cards:
            if card['character_id'] in duplicates:
                card.update(character_id=None,name=None,variant=None,unit_icon_id=None,trusted=False)
        selected=[c['character_id'] for c in (cards if page=='opening' else members) if c['selected'] and c['trusted']]
        if len(set(selected))!=len(selected):
            raise BatchStopped('character_identity_ambiguous')

        # Actual semantic/portrait identity determines motion; animated unknown

        # texture does not veto fresh trusted targets. Unknown cards never

        # acquire a character identity; list motion is independent of identity.
        if page=='opening' and observed_count is not None and (type(observed_count) is not int or not 0<=observed_count<=3):
            raise BatchStopped('character_count_unknown')
        count=observed_count if page=='opening' else len(selected)
        unknown_pixels=[hashlib.sha256(frame[max(0,c['box'][1]):min(frame.shape[0],c['box'][1]+c['box'][3]),
            c['box'][0]:c['box'][0]+c['box'][2]].tobytes()).hexdigest() for c in cards if not c['trusted']]
        unknown_visual=_unknown_visual_fingerprint(frame,[c['box'] for c in cards if not c['trusted']])
        signature=_viewport_signature(frame,page=page,cards=cards,members=members,boxes=boxes,
            current_filter=current_filter,count=count,scroll=scroll)

        # Stable selection means the same business identities, not pixel geometry.
        # The viewport signature remains diagnostic motion evidence only.
        selection=(page,current_filter,count,tab,
            tuple(sorted((c['character_id'] or '',c['trusted']) for c in cards if page=='opening' and c['selected'])),
            tuple((c['character_id'],c['trusted']) for c in members))
        pending=self.pending.get(page);stable=bool(pending and pending[0]==selection and pending[1]>=1)
        self.pending[page]=(selection,pending[1]+1 if pending and pending[0]==selection else 1)
        self.revision+=not bool(pending and pending[0]==selection)
        observation=dict(page=page,filter=current_filter,boxes=[list(b) for b in boxes],cards=cards,members=members,
            selected=sorted(selected),scrollbar=scroll,signature=signature,stable=stable,
            revision=self.revision,boss_tab=tab,unknown_pixels=unknown_pixels,unknown_visual_fingerprint=unknown_visual)
        if members_only:observation['members_only']=True
        if stable and not members_only:self.previous[page]=observation
        return observation


def character_pipeline(namespace):
    """Only dormant native actions; each input requires fresh custom mode params."""
    nodes={}

    def custom(suffix,action='DoNothing',**extra):
        return dict(recognition='Custom',custom_recognition=CALLBACK,
            custom_recognition_param=dict(mode='unqualified'),action=action,next=[],timeout=1500,
            pre_delay=0,post_delay=0,**extra)
    nodes[namespace+'Read']=custom('Read')
    nodes[namespace+'ToggleOnce']=custom('ToggleOnce','Click',target=True,max_hit=1)
    nodes[namespace+'FilterOnce']=custom('FilterOnce','Click',target=True,max_hit=1)
    nodes[namespace+'FilterStable']=custom('FilterStable')
    nodes[namespace+'TabOnce']=custom('TabOnce','Click',target=True,max_hit=1)
    nodes[namespace+'ScrollOnce']=custom('ScrollOnce','Swipe',begin=[640,460],end=[640,260],duration=450,max_hit=1)
    nodes[namespace+'StartOnce']=custom('StartOnce','Click',target=True,max_hit=1)
    nodes[namespace+'InviteOnce']=custom('InviteOnce','Click',target=True,max_hit=1)
    nodes[namespace+'OpeningCount']=dict(recognition='OCR',roi=[1170,85,80,40],expected='^[0-3]/[1-3]$',threshold=.8,
        action='DoNothing',next=[],timeout=1000,pre_delay=0,post_delay=0)

    # Bottom-left owned-party counter on the invitation picker. It only advances
    # when an invitation is actually applied, so callers can prove a joined role
    # even when the reflowed list no longer identifies every portrait. Recognition
    # only: the counter is a single small line, and detection on a tight crop is
    # unreliable for one-digit values (measured 3-9 early runs).
    nodes[namespace+'PartyCount']=dict(recognition='OCR',roi=[190,628,40,26],expected='^[0-9]{1,3}$',threshold=.8,only_rec=True,
        action='DoNothing',next=[],timeout=1000,pre_delay=0,post_delay=0)
    for name in FILTERS:
        for page in ('opening','battle','boss'):

            # Same-frame OCR locates the actual labelled control. Opening and

            # battle headers differ after scaling; never click reference boxes.
            roi=FILTER_ROIS[page]
            nodes[namespace+page+'Filter'+name]=dict(recognition='OCR',roi=roi,expected=_FILTER_PATTERNS[name],threshold=_FILTER_THRESHOLD,
                action='DoNothing',next=[],timeout=1000,pre_delay=0,post_delay=0)
            _remember_evidence(namespace+page+'Filter'+name,_FILTER_KEYS[name])
    nodes[namespace+'EffectiveEmptyNotice']=dict(recognition='OCR',roi=[525,250,260,230],expected=ocr_texts.text('labyrinth.filter.empty_notice'),threshold=.8,action='DoNothing',next=[],timeout=1000,pre_delay=0,post_delay=0)
    _remember_evidence(namespace+'EffectiveEmptyNotice','labyrinth.filter.empty_notice')
    for i,box in enumerate(BOSS_TABS,1):
        nodes[namespace+'BossTabLabel'+str(i)]=dict(recognition='OCR',roi=list(box),expected=ocr_texts.pattern('labyrinth.team.boss_tab',{'tab':i}),threshold=.8,
            action='DoNothing',next=[],timeout=1000,pre_delay=0,post_delay=0)
        _remember_evidence(namespace+'BossTabLabel'+str(i),'labyrinth.team.boss_tab',{'tab':i})
    from .arrivals import NAME_ROIS,_ocr
    nodes.update({namespace+'JoinedName'+str(i):_ocr('.+',roi) for i,roi in enumerate(NAME_ROIS)})
    from copy import deepcopy
    from .interruptions import date_changed_pipeline
    from .session import reconnect_pipeline
    for pipeline,root in ((date_changed_pipeline(),'LabyDateChangedObserved'),(reconnect_pipeline(),'LabyDisconnect6002Observed')):
        nodes.update({key:deepcopy(pipeline[key]) for key in [root]+pipeline[root]['all_of']})
    return nodes


def _complete_opening_header(result):
    """The six predicates share one OCR region. Accept only a complete ordered row."""
    if (getattr(result, 'algorithm', None) != 'OCR' or type(getattr(result, 'reco_id', None)) is not int
            or result.reco_id <= 0 or result.hit is not True):
        return None
    raw = result.raw_detail
    words = raw.get('all') if type(raw) is dict else None
    if (type(words) is not list or len(words) != len(FILTERS) - 1
            or raw.get('filtered') != words[:1] or raw.get('best') != words[0]):
        return None
    left, top, width, height = FILTER_ROIS['opening']
    previous = left
    for pattern, word in zip(_FILTER_HEADER_PATTERNS, words):
        if (type(word) is not dict or type(word.get('text')) is not str
                or re.fullmatch(pattern, word.get('text')) is None
                or type(word.get('score')) not in (int, float) or not _FILTER_THRESHOLD < word['score'] <= 1
                or type(word.get('box')) is not list or len(word['box']) != 4
                or any(type(n) is not int for n in word['box'])):
            return None
        x, y, w, h = word['box']
        if not (previous <= x < x + w <= left + width and top <= y < y + h <= top + height):
            return None
        previous = x + w
    return words


def _opening_filter(context, image, namespace):
    prefix = namespace + 'openingFilter'
    first = context.run_recognition(prefix + 'ALL', image)
    words = _complete_opening_header(first)
    scores = []
    for index, name in enumerate(FILTERS[:-1]):
        if words is not None:
            word = words[index]
        else:
            result = first if not index else context.run_recognition(prefix + name, image)
            if result is None or not result.hit:
                continue
            word = _native_word(result)
        x, y, w, h = word['box']
        left, top = max(0, x - 30), max(0, y - 15)
        expanded = (left, top, min(image.shape[1] - left, w + 60), min(image.shape[0] - top, h + 30))
        scores.append((name, _blue(image, expanded)))
    name, score = max(scores, key=lambda value: value[1], default=(None, 0))
    return name if score >= .35 else None


def _native_word(result):
    detail=result.raw_detail if result is not None and result.hit else None
    values=detail.get('filtered') if type(detail) is dict else None
    if (type(values) is not list or not values or type(values[0]) is not dict or detail.get('best')!=values[0]
        or any(v!=values[0] for v in values)):raise BatchStopped('character_page_unknown')
    value=values[0]
    if type(value.get('text')) is not str or type(value.get('box')) is not list:raise BatchStopped('character_page_unknown')
    return value


def _party_count(result):
    """Owned-party counter reading; None unless one clean 0-999 number matched."""
    detail=result.raw_detail if result is not None and result.hit else None
    values=detail.get('filtered') if type(detail) is dict else None
    if type(values) is not list or len(values)!=1 or type(values[0]) is not dict:return None
    text=values[0].get('text')
    if type(text) is not str or not text.isdigit() or not 1<=len(text)<=3:return None
    return int(text)


class CharacterRecognition(CustomRecognition):
    """Maa callback adapter; matching, guard and input target use argv.image."""

    def __init__(self,namespace,recognizer):
        super().__init__()
        self.namespace,self.recognizer=namespace,recognizer

    def analyze(self,context,argv):
        sample = {}
        try:
            return self._analyze(context, argv, sample)
        finally:
            # Keep scalars only. The owner reads this after job completion.
            self.last_sample = (getattr(getattr(argv, 'task_detail', None), 'task_id', None), sample)

    def _analyze(self, context, argv, sample):
        try:
            params=json.loads(argv.custom_recognition_param);mode=params.get('mode');page=params.get('page')
            if mode not in ('read','toggle','filter','freeze','scroll','tab','start','invite') or page not in ('opening','battle','boss','roster','reward','joined'):return None
            members_only=params.get('members_only') is True
            if members_only and (mode!='read' or page not in ('battle','boss')):return None

            expected_roster=params.get('expected_roster')
            if expected_roster is not None:
                if (page!='opening' or type(expected_roster) not in (list,tuple) or not expected_roster
                        or len(expected_roster)>40
                        or any(type(value) is not str or re.fullmatch(r'[0-9]{4,6}',value) is None for value in expected_roster)
                        or len(set(expected_roster))!=len(expected_roster)):return None
                expected_roster=tuple(expected_roster)
            if self.recognizer.stopped() or context.tasker.stopping:return None
            context = same_frame_context(context, argv.image)
            for interrupt in ('LabyDateChangedObserved','LabyDisconnect6002Observed'):
                seen=context.run_recognition(interrupt,argv.image)
                if seen is not None and seen.hit:return None
            if page == 'joined':
                return self._joined(context, argv.image, mode, params)
            if page == 'reward':
                return self._reward(context, argv.image, mode, params)
            anchors={'opening':('LabyOpeningRosterTitle','LabyOpeningRosterPrompt'),
                'battle':('LabyTeamTitle','LabyTeamMembersLabel'),'boss':('LabyTeamTitle',*[self.namespace+'BossTabLabel'+str(i) for i in range(1,4)]),
                'roster':('LabyRosterTitle','LabyRosterRoleTab')}[page]
            for name in anchors:
                result=context.run_recognition(name,argv.image)
                if result is None or not result.hit:
                    sample.update(issue='page_anchor_missing', anchor=name.removeprefix(self.namespace))
                    return None
            if mode == 'freeze':
                return self._freeze(context, argv.image, page, params, sample)
            if page=='opening' and mode in ('filter','scroll','invite'):
                self.recognizer.opening_toggle=None
            if mode=='filter':
                target=params.get('filter')
                if page not in FILTER_ROIS or target not in FILTERS:return None
                if page=='boss' and boss_team_index(argv.image) is None:return None
                word=_native_word(context.run_recognition(self.namespace+page+'Filter'+target,argv.image))
                if self.recognizer.stopped() or context.tasker.stopping:return None
                return self.AnalyzeResult(word['box'],dict(page=page,filter=_selected_filter(argv.image,page)))

            observation = self._observe_roster(context, argv.image, page, mode, params,
                                               expected_roster, members_only, sample)
            if observation is None:
                return None
            box = self._target(context, argv.image, page, mode, params, observation)
            if box is None or self.recognizer.stopped() or context.tasker.stopping:
                return None
            return self.AnalyzeResult(box, observation)
        except Exception as error:
            import logging
            sample['issue'] = ('identity_conflict' if error.args == ('character_identity_ambiguous',)
                               else 'recognition_exception')
            logging.getLogger(__name__).error("Labyrinth character recognition failed: %s",type(error).__name__)
            return None

    def _joined(self, context, image, mode, params):
        if mode!='read':return None
        for name in ('LabyRoleRewardJoinedTitle','LabyRoleRewardJoinedClose'):
            seen=context.run_recognition(name,image)
            if seen is None or not seen.hit:return None
        # Upstream Joined uses the full icon pack at these three slots.
        # Reuse measured card presence to ignore genuinely empty rows.
        portraits=[];matcher=self.recognizer.matcher;prepared=dict(frame=image)
        for slot,y in enumerate((233,327,421)):
            box=(353,y,60,60)
            if card_presence(image,box)<.055:continue
            if slot!=len(portraits):return None
            mask=IconMask(right=True,top_left=True)
            match=matcher.match(image,box,mask=mask,_prepared=prepared)
            if not match.trusted:match=matcher.refine(image,box,match,mask=mask,_prepared=prepared)
            portrait=dict(asdict(match),slot=slot,box=list(box),identity_source='portrait',name_native=[])
            word=named=None
            try:
                word=_native_word(context.run_recognition(self.namespace+'JoinedName'+str(slot),image))
            except BatchStopped:pass
            if word is not None:
                portrait['name_native']=[word]
                try:named=resolve_character_name(word['text'])
                except BatchStopped:pass
            if match.trusted:
                if named is not None and named!=match.character_id:return None
            elif named is not None:
                portrait.update(character_id=named,name=word['text'],trusted=True,identity_source='maa_name')
            else:return None
            portraits.append(portrait)
        roles=[p['character_id'] for p in portraits]
        if not roles or len(set(roles))!=len(roles):return None
        if params.get('expected_role') is not None and roles!=[params['expected_role']]:return None
        if ('expected_unit_ids' in params and
                sorted(game_unit_id(role) for role in roles) != params['expected_unit_ids']):
            return None
        detail=dict(page='joined',joined_identity_schema='joined-fullpack-v1',roles_joined=roles,
            portrait=portraits[0],portraits=portraits)
        if params.get('read_gold') is True:
            from .screen_inventory_gold import read_dialog_gold
            gold=read_dialog_gold(context,image)
            if gold is not None:detail['gold']=gold
        return self.AnalyzeResult([0,0,1,1],detail)

    def _reward(self, context, image, mode, params):
        if mode!='read':return None
        for name in ('LabyRoleRewardTitle','LabyRoleRewardRemaining'):
            seen=context.run_recognition(name,image)
            if seen is None or not seen.hit:return None
        remaining_result=seen
        slot=params.get('expected_slot');names={}
        for index in range(3) if slot is None else (slot,):
            seen=context.run_recognition('LabyRoleRewardName'+str(index),image)
            raw=getattr(seen,'raw_detail',None)
            names[index]=None if seen is None else raw.get('filtered',()) if seen.hit and type(raw) is dict else ()
        observation=self.recognizer.reward_offers(image,slot=slot,name_words=names)
        if slot is None:
            remaining=_native_word(remaining_result)
            match=(re.fullmatch(ocr_texts.text('labyrinth.role_reward.remaining_capture'),
                                remaining['text']) if remaining else None)
            if match is None:return None
            observation['remaining']=int(match.group(1))
        if params.get('expected_role') is not None:
            from .rewards import reward_identity_safe
            selected=observation['cards'][0]
            if not reward_identity_safe(selected) or selected['character_id']!=params['expected_role']:return None
        expected=params.get('expected_roles')
        if expected is not None and expected!=[c['character_id'] for c in observation['cards']]:return None
        return self.AnalyzeResult([0,0,1,1],observation)

    def _freeze(self, context, image, page, params, sample):
        import time
        from maa.pipeline import JWaitFreezes
        budget=params.get('freeze_timeout_ms')
        if page not in FILTER_ROIS or type(budget) is not int or not 0<budget<=2500:return None
        if page=='boss' and boss_team_index(image) is None:return None
        deadline=time.monotonic()+budget/1000
        if self.recognizer.stopped() or context.tasker.stopping:return None
        # One native wait retains its first frame even when capture exceeds 500 ms.
        frozen=context.wait_freezes(wait_freezes_param=JWaitFreezes(time=200,
            target=FILTER_ROIS[page],threshold=.98,method=5,rate_limit=100,timeout=budget))
        if self.recognizer.stopped() or context.tasker.stopping:return None
        if not frozen or time.monotonic()>=deadline:
            sample['issue'] = 'filter_unstable'
            return None
        return self.AnalyzeResult([0,0,1,1],dict(page=page,filter_frozen=True))

    def _observe_roster(self, context, image, page, mode, params, expected_roster, members_only, sample):
        current_filter = (_opening_filter(context, image, self.namespace) if page == 'opening'
                          else _selected_filter(image, page))

        # Count is actual same-frame OCR, never supplied expected state.
        count_word=_native_word(context.run_recognition(self.namespace+'OpeningCount',image)) if page=='opening' else None
        count=int(count_word['text'][0]) if count_word is not None else None

        # Removal targets a current member. The full same-frame member check below
        # still guards the click. Keep the full candidate/empty-notice guard on other filters.
        expected=params.get('expected_selected')
        if (mode=='toggle' and page in ('battle','boss') and current_filter in ('ALL',*ATTRIBUTE_HUES)
                and type(expected) is list and params.get('role_id') in expected):
            members_only=True

        portrait_start = perf_counter()
        observation=self.recognizer.recognize(image,page,roster=params.get('roster'),
            expected_roster=expected_roster if page=='opening' else None,
            current_filter=current_filter,observed_count=count,**({'members_only':True} if members_only else {}))

        sample['portrait_ms'] = round((perf_counter() - portrait_start) * 1000)
        if page=='opening':
            observation['count']=count;observation['count_native']=count_word
            observation['required_count']=int(count_word['text'][-1]) if count_word is not None else None
            if mode=='read':
                party=_party_count(context.run_recognition(self.namespace+'PartyCount',image))
                if party is not None:observation['party_count']=party

        else:observation['count']=len(observation['selected'])
        if page in ('battle', 'boss', 'opening'):
            sample.update(filter=current_filter, selected=player_log.role_ids(observation.get('selected')),
                          stable=observation.get('stable'), tab=observation.get('boss_tab'),
                          members_only=members_only, card_count=len(observation.get('cards', ())))
            if any(not c.get('trusted') for c in observation.get('members', ())):
                sample['issue'] = 'member_untrusted'
            elif getattr(self.recognizer, 'last_collision', False):
                sample['issue'] = 'candidate_collision'
            elif not observation.get('stable'):
                sample['issue'] = 'selection_unstable'
        if not members_only and page in ('battle','boss') and current_filter=='EFFECTIVE_EFFECT' and not observation['cards']:
            notice=context.run_recognition(self.namespace+'EffectiveEmptyNotice',image)
            sample['empty_verified'] = bool(notice is not None and notice.hit)
            if not sample['empty_verified']:
                sample['issue'] = 'empty_unconfirmed'
                return None
            sample.update(stable=True)
            if sample.get('issue') == 'selection_unstable':
                sample.pop('issue')
            observation.update(empty_effective_verified=True,empty_effective_native=_native_word(notice),stable=True)
        if page == 'boss' and observation['boss_tab'] is None:
            sample['issue'] = 'boss_tab_unknown'
            return None
        return observation

    def _toggle_target(self, page, params, observation):
        if not observation['stable']:return None
        if page=='boss' and 'expected_tab' in params and observation['boss_tab']!=params['expected_tab']:return None
        role=params.get('role_id');expected=params.get('expected_selected')
        if type(expected) is not list or expected!=sorted(set(expected)) or role not in self.recognizer.matcher.names:return None
        if page=='opening':
            if any(c['selected'] and not c['trusted'] for c in observation['cards']):return None
            if observation['count']!=len(expected) or not set(observation['selected'])<=set(expected) or role in expected:return None
            choices=[c for c in observation['cards'] if c['trusted'] and c['character_id']==role and not c['selected']]
        else:
            if any(not c['trusted'] for c in observation['members']) or observation['selected']!=expected:return None
            choices=[c for c in (observation['members'] if role in expected else observation['cards'])
                if c['trusted'] and c['character_id']==role]
        if len(choices)!=1:return None
        box=choices[0]['box']
        if page=='opening':
            self.recognizer.opening_toggle=(observation,role,observation['count'])

        # Upstream opening taps 50%/45%; team select/deselect taps center.

        # Return an exact Maa target while retaining the full observed card.
        if page in ('opening','battle','boss'):
            x,y,w,h=box

            # Free event picks the upstream card's lower-left plus control.
            free=page=='opening' and params.get('event_free') is True
            box=[x+min(w-1,math.floor(w*(.16 if free else .50)+.5)),
                y+min(h-1,math.floor(h*(.84 if free else .45 if page=='opening' else .50)+.5)),1,1]
        return box

    def _target(self, context, image, page, mode, params, observation):
        if mode == 'toggle':
            return self._toggle_target(page, params, observation)
        if mode == 'scroll':
            if params.get('direction') not in ('up', 'down'):
                return None
            # Use the current viewport, never a remembered target.
            return list(VIEWPORTS[page])
        if mode == 'tab':
            tab = params.get('tab')
            if (page != 'boss' or type(tab) is not int or not 1 <= tab <= 3
                    or params.get('expected_tab') != observation['boss_tab']):
                return None
            return list(BOSS_TABS[tab - 1])
        if mode == 'read':
            return [0, 0, 1, 1]

        expected = params.get('expected_selected')
        if mode == 'invite':
            required=params.get('required_count',3)

            if (page!='opening' or type(required) is not int or not 1<=required<=3
                or not observation['stable'] or observation['count']!=required
                or observation['required_count']!=required
                or type(expected) is not list or expected!=sorted(set(expected)) or len(expected)!=required
                or not set(observation['selected'])<=set(expected) or any(c['selected'] and not c['trusted'] for c in observation['cards'])):return None
            prefix = 'LabyOpeningInvite'
        elif mode == 'start':
            if (not observation['stable'] or any(not c['trusted'] for c in observation['members'])
                or type(expected) is not list or expected!=observation['selected']
                or params.get('expected_size')!=len(expected)):return None
            if page=='boss':
                teams=params.get('expected_teams')
                if (observation['boss_tab']!=3 or type(teams) is not list or len(teams)!=3
                    or any(type(team) is not list or team!=sorted(set(team)) or len(team)>5 for team in teams)
                    or not any(teams) or teams[2]!=expected):return None
                all_ids=[role for team in teams for role in team]
                if len(all_ids)!=len(set(all_ids)) or any(role not in self.recognizer.matcher.names for role in all_ids):return None
            elif not 1<=len(expected)<=5:return None
            prefix = 'LabyTeamBattleStart'
        else:
            return None
        button = context.run_recognition(prefix + 'Label', image)
        bright = context.run_recognition(prefix + 'Bright', image)
        if button is None or not button.hit or button.box is None or bright is None or not bright.hit:
            return None
        return list(button.box)


class MaaCharacters:
    """Owner-scoped native registration, observation and transactional inputs."""

    def __init__(self,tasker,*,recognizer=None,timings=None):
        from uuid import uuid4
        from .timing import Timings
        self.tasker=tasker;self.timings=timings or Timings();self.recognizer=recognizer or CharacterRecognizer(stopped=lambda:bool(getattr(self.tasker,'stopping',False)))
        self.namespace='LabyCharacters'+uuid4().hex
        self.callback=CharacterRecognition(self.namespace,self.recognizer)
        if not tasker.resource.register_custom_recognition(CALLBACK,self.callback):raise BatchStopped('character_callback_unavailable')
        if not tasker.resource.override_pipeline(character_pipeline(self.namespace)):raise BatchStopped('character_pipeline_unavailable')

    def run(self,suffix,params,*,input=False):
        from .. import native
        from .game_session import _root
        node=self.namespace+suffix;resource=self.tasker.resource;original=resource.get_node_data(node)
        if suffix=='FilterStable':
            params=dict(params,freeze_timeout_ms=max(0,int(min(2500,(native.RUN_DEADLINE.get()-native.active_now())*1000))))
        changes=dict(custom_recognition_param=params)
        # Only the optional successor probe can return to the scene loop on a miss.
        # A disappearing joined panel must not be polled as the same page for 1.5 s.
        if suffix == 'Read' and not input and params.get('page') == 'joined' and params.get('probe_once') is True:
            changes['timeout'] = 0
        if suffix=='ScrollOnce':
            page=params['page'];x,y,w,h=VIEWPORTS[page]
            start=[x+w//2,y+int(h*.80)];end=[x+w//2,y+int(h*.22)]
            if params['direction']=='up':start,end=end,start
            changes.update(begin=start,end=end)
        if not resource.override_pipeline({node:changes}):
            if input:raise native.NativeInputNotSent(dict(input_execution='not_sent',pre_input_validation_failed=True,reason='character_guard_failed'))
            raise BatchStopped('character_guard_failed')
        try:
            with self.timings.measure('page_wait'):receipt=native.run(self.tasker,node,reset_hits=(node,) if input else ())
            if suffix in ('Read', 'FilterStable'):
                task_id, sample = getattr(getattr(self, 'callback', None), 'last_sample', (None, None))
                if task_id and task_id == receipt.get('task_id'):
                    player_log.character_sample(task_id, sample)
            root=_root(receipt,node);action=root.get('action')
            if type(action) is not dict or action.get('name')!=node or action.get('success') is not True:
                raise BatchStopped('character_input_unknown' if input else 'character_readback_unknown')

            # Input callers consume only the native ACK. This owned namespace
            # is configured again on every call; restoring temporary parameters
            # or parsing business detail here must not hide a completed click.
            if input:return None,receipt
            raw=root.get('recognition');best=raw.get('best') if type(raw) is dict else None
            detail=best.get('detail') if type(best) is dict else None
            if type(detail) is not dict or detail.get('page')!=params['page']:raise BatchStopped('character_readback_unknown')
            if params['page']=='joined':
                from .portrait_cache import joined_portrait_readback
                joined_portrait_readback(receipt)
            if suffix=='FilterStable' and detail.get('filter_frozen') is not True:raise BatchStopped('character_readback_unknown')
        except BaseException:
            try:
                restored = resource.override_pipeline({node:original})
            except Exception:
                restored = False
            if not restored and 'timeout' in changes:
                raise BatchStopped('character_guard_restore_failed')
            raise
        else:
            if not resource.override_pipeline({node:original}):raise BatchStopped('character_guard_restore_failed')
            return detail,receipt

    def probe(self,batch,page,*,roster=None):
        """Read an optional same-page successor within the caller's deadline."""
        from .. import native

        params = dict(mode='read', page=page, roster=list(roster) if roster else None)
        if page == 'joined':
            params['probe_once'] = True
        for attempt in range(CHARACTER_READ_STALL_RETRIES + 1):
            batch.checkpoint()
            try:
                with native.bounded(READ_TIMEOUT_SECONDS):
                    observation, _ = self.run('Read', params)
            except BatchStopped as error:
                batch.checkpoint()
                if error.args not in (('game_session_readback_unknown',), ('character_readback_unknown',)):
                    raise
                return None
            except RuntimeError as error:
                batch.checkpoint()
                if (attempt >= CHARACTER_READ_STALL_RETRIES
                        or not native.retry_after_stall(error, self.tasker)
                        or native.active_now() >= native.RUN_DEADLINE.get()):
                    raise
                continue
            batch.checkpoint()
            return observation

    def wait_for(self,batch,page,predicate,*,roster=None,expected_roster=None,timeout=12,members_only=False,confirm_candidates=False):
        from .. import native
        deadline=min(native.RUN_DEADLINE.get(),native.active_now()+timeout)
        started = native.active_now()
        observations=0
        last=None
        stalls=0
        probe_members = members_only or confirm_candidates

        def report(error,*,retrying=False):
            from .. import player_log
            reason=str(error)
            if reason not in ('character_feedback_unknown','character_readback_unknown','character_stability_unknown'):return
            summary='无'
            if type(last) is dict:
                selected=last.get('selected') or ()
                summary=f"count={last.get('count')}，已识别选中={len(selected)}"
            transcript=native.stall_transcript(getattr(error,'__cause__',None))
            pending=f'，{transcript}' if transcript else ''
            player_log.text(f'黎明界选人确认未完成（{reason}）：已完成观察={observations}，最后一次 {summary}{pending}'
                            +('，将重读一帧。' if retrying else '。'))
        try:
            while True:
                if native.active_now()>=deadline:raise BatchStopped('character_feedback_unknown')
                token=native.RUN_DEADLINE.set(deadline)
                try:
                    arguments=dict(roster=roster,stable=False)
                    if probe_members:arguments['members_only']=True
                    if expected_roster is not None:arguments['expected_roster']=expected_roster
                    observation,receipt=self.read(batch,page,**arguments)
                    observations+=1;last=observation
                    batch.checkpoint()
                    if observation['stable'] and isinstance(receipt, dict):
                        player_log.transition_details(last_page=page,
                                                      last_task=receipt.get('task_id'),
                                                      last_filter=observation.get('filter'))
                    if native.active_now()>=deadline:raise BatchStopped('character_feedback_unknown')
                    if confirm_candidates:
                        # Only scan the grid after the expected members appear. A
                        # changed selection or tab sends us back to member probes.
                        matched = predicate(observation)
                        accepted = matched and observation['stable'] and not probe_members
                        probe_members = not matched
                    else:
                        accepted=observation['stable'] and predicate(observation)
                    batch.checkpoint()
                    if native.active_now()>=deadline:raise BatchStopped('character_feedback_unknown')
                    if accepted:return observation,receipt

                except BatchStopped as error:
                    # One read-only frame may be re-issued after the stalled
                    # dispatch stopped idle; input is never repeated.
                    cause=getattr(error,'__cause__',None)
                    if stalls >= CHARACTER_READ_STALL_RETRIES:
                        decision = 'retry_limit'
                    elif cause is None or not native.wait_timeout(cause):
                        decision = 'not_native_timeout'
                    elif not native.retry_after_stall(cause, self.tasker):
                        decision = 'idle_unconfirmed_or_blocked'
                    elif native.active_now() >= deadline:
                        decision = 'budget_exhausted'
                    else:
                        decision = 'retry_read_only'
                    player_log.transition_details(retry_decision=decision)
                    if decision != 'retry_read_only':
                        raise
                    stalls+=1
                    report(error,retrying=True)
                    continue
                finally:native.RUN_DEADLINE.reset(token)
        except BatchStopped as error:
            now = native.active_now()
            player_log.transition_details(observations=observations, retries=stalls,
                wait_ms=round((now-started)*1000), budget_ms=max(0, round((deadline-started)*1000)),
                remaining_ms=max(0, round((deadline-now)*1000)))
            if now >= deadline and stalls < CHARACTER_READ_STALL_RETRIES:
                player_log.transition_details(retry_decision='budget_exhausted')
            report(error)
            raise

    def read(self,batch,page,*,roster=None,expected_roster=None,stable=True,timeout=READ_TIMEOUT_SECONDS,expected_role=None,members_only=False):
        from .. import native
        deadline=min(native.RUN_DEADLINE.get(),native.active_now()+timeout)
        timeout_reason='character_stability_unknown' if stable else 'character_readback_unknown'
        last_error=None
        while True:
            batch.checkpoint()
            if native.active_now()>=deadline:raise BatchStopped(timeout_reason) from last_error
            token=native.RUN_DEADLINE.set(deadline)
            try:
                try:observation,receipt=self.run('Read',dict(mode='read',page=page,roster=list(roster) if roster else None,**({'expected_roster':list(expected_roster)} if expected_roster else {}),**({'expected_role':expected_role} if expected_role is not None else {}),**({'members_only':True} if members_only else {})))
                except BatchStopped as error:
                    batch.checkpoint()
                    if str(error) not in ('game_session_readback_unknown','character_readback_unknown'):raise
                    last_error=error
                    continue
                except RuntimeError as error:
                    if not native.wait_timeout(error):raise
                    batch.checkpoint()  # A real Stop takes priority over the read budget.
                    raise BatchStopped(timeout_reason) from error
            finally:native.RUN_DEADLINE.reset(token)
            batch.checkpoint()
            if native.active_now()>=deadline:raise BatchStopped(timeout_reason) from last_error
            if not stable or observation['stable']:return observation,receipt


class CharacterNotFound(BatchStopped):
    """A completed visible-list search, not an unknown input or lost identity."""
    def __init__(self,targets,observation,exhausted_filters):
        super().__init__('character_not_visible')
        self.targets=tuple(sorted(set(targets)))
        self.observation=observation
        self.exhausted_filters=tuple(exhausted_filters)


class CharacterNavigation:
    """Bounded page-scoped probe inputs, each settled by a new native read."""

    def __init__(self,characters,stamp,*,roster=None,expected_roster=None):
        self.characters,self.stamp,self.roster=characters,stamp,roster
        self.expected_roster=tuple(expected_roster) if expected_roster else None
        self.formation_sightings={}

    def move(self,batch,enter_id,page,observation,*,direction=None,filter=None,tab=None,block_id=None):
        from .. import player_log
        params=dict(page=page)
        # Keep the existing owned roster through navigation and feedback.
        if self.roster is not None:params['roster']=list(self.roster)
        if self.expected_roster is not None:params['expected_roster']=list(self.expected_roster)
        if direction is not None:
            suffix='ScrollOnce';kind='character_scroll';params.update(mode='scroll',direction=direction,signature=observation['signature'])
            fields=dict(enter_id=enter_id,page=page,direction=direction)
        elif filter is not None:
            suffix='FilterOnce';kind='character_filter';params.update(mode='filter',filter=filter)
            fields=dict(enter_id=enter_id,page=page,filter=filter)
        elif tab is not None:
            suffix='TabOnce';kind='boss_team_tab';params.update(mode='tab',tab=tab,expected_tab=observation['boss_tab'])
            fields=dict(enter_id=enter_id,page=page,tab=tab)
        else:raise ValueError('character_move_required')
        if block_id is not None:fields['block_id']=block_id

        def send(oid):
            batch.checkpoint()
            if filter is not None:
                player_log.begin_transition(kind, oid, page, (page,), target_filter=filter,
                                            team=observation.get('boss_tab'), block_id=block_id,
                                            roster=player_log.role_ids(self.roster),
                                            expected_roster=player_log.role_ids(self.expected_roster),
                                            combat_kind=('boss' if page=='boss' else 'ex_challenge'
                                                         if page=='battle' and filter=='EFFECTIVE_EFFECT' else None),
                                            operation_budget_ms=12000)
            sent=self.characters.run(suffix,params,input=True)[1]
            if filter is not None:
                player_log.transition_confirmed(sent)
            batch.checkpoint()
            return self.stamp(source='maa',operation_id=oid,**fields,native=sent,input_native=sent,
                input_action_verified=True,client_page_verified=False)
        from .. import native
        token=native.RUN_DEADLINE.set(min(native.RUN_DEADLINE.get(),native.active_now()+12)) if filter is not None else None
        try:
            clicked=batch.transaction(kind,fields,send)
            if filter is not None:
                player_log.transition_details(stage='filter_stability')
                batch.checkpoint()
                try:self.characters.run('FilterStable',dict(params,mode='freeze'),input=False)
                except (BatchStopped,RuntimeError) as error:
                    batch.checkpoint()
                    if str(error) not in ('game_session_readback_unknown','character_readback_unknown',
                        'Native task exceeded 90 seconds or inspection deadline',
                        'Inspection deadline exceeded before task input',
                        'Context deadline exceeded after synchronous return; outcome unknown'):raise
                    raise BatchStopped('character_feedback_unknown') from error
                batch.checkpoint()
            previous=None
            def settled(value):
                nonlocal previous
                if (filter is not None and value['filter']!=filter) or (tab is not None and value['boss_tab']!=tab):return False
                if direction is None:return True
                # An ACK proves the swipe, not that the list has finished rebounding.
                # Sample only post-ACK reads, without making portrait confidence a motion gate.
                before=previous;previous=value
                if before is None:return False
                def position(view):
                    scroll=view.get('scrollbar',{});pos=scroll.get('position')
                    return pos if (scroll.get('visible') is True and scroll.get('can_scroll') is True
                        and type(pos) in (int,float) and math.isfinite(pos) and 0<=pos<=1) else None
                a,b=position(before),position(value)
                if a is not None or b is not None:return a is not None and b is not None and abs(a-b)<=.02
                return self.unchanged(before,value)
            if filter is not None:
                player_log.transition_details(stage='filter_readback')
            after,receipt=self.characters.wait_for(batch,page,settled,**({'roster':self.roster} if self.roster is not None else {}),
                **({'expected_roster':self.expected_roster} if self.expected_roster is not None else {}))
            batch.observation(self.stamp(source='maa',operation_id=clicked['operation_id'],**fields,native=receipt,
                input_native=clicked['input_native'],input_action_verified=True,client_page_verified=True),**fields)
            if filter is not None:
                player_log.end_transition()
            return after
        except RuntimeError as error:
            if filter is not None:
                player_log.transition_error(error)
            raise
        finally:
            if token is not None:native.RUN_DEADLINE.reset(token)

    @staticmethod
    def trusted_content(observation):
        cards=observation.get('cards',())
        return observation.get('stable') is True and (any(c.get('trusted') is True for c in cards)
            or not cards and observation.get('filter')=='EFFECTIVE_EFFECT' and observation.get('empty_effective_verified') is True)

    @staticmethod
    def unchanged(before,after):
        """Keep exact evidence, or whole visible card identities plus stationary scrollbar.
        Elastic rebound can move every box without changing the list contents.
        """
        if before.get('signature') is not None and before['signature']==after.get('signature'):return True
        def content(value,*,whole=False):
            def rows(key):
                result=[];viewport=VIEWPORTS.get(value.get('page'))
                for c in value.get(key,()):
                    slot=c.get('slot_id');box=c.get('box')
                    if whole and key=='cards' and viewport and box:
                        # Rebound clips a row and renumbers slots; its presence is not list motion.
                        if box[1]<viewport[1] or box[1]+box[3]>viewport[1]+viewport[3]:continue
                        slot=None
                    result.append((slot,c.get('character_id'),c.get('trusted'),
                        c.get('selected') if value.get('page')=='opening' or key=='members' else None))
                return tuple(result)
            return (value.get('page'),value.get('filter'),value.get('count'),value.get('boss_tab'),rows('cards'),rows('members'))
        if content(before)!=content(after):
            if content(before,whole=True)!=content(after,whole=True):return False
            # Fresh trusted identities must reach the next scan/seek iteration.
            if not {c.get('character_id') for c in after.get('cards',()) if c.get('trusted')} <= {c.get('character_id') for c in before.get('cards',()) if c.get('trusted')}:return False
        a,b=before.get('scrollbar',{}),after.get('scrollbar',{})
        if not a.get('visible') or not b.get('visible'):return False
        if a.get('can_scroll') is False and b.get('can_scroll') is False:return True
        x,y=a.get('position'),b.get('position')
        # Same native scrollbar tolerance already used by the viewport cache.
        return type(x) in (int,float) and type(y) in (int,float) and math.isfinite(x) and math.isfinite(y) and abs(x-y)<=.02

    @classmethod
    def same_scroll_view(cls,before,after,direction):
        if any(before.get(k)!=after.get(k) for k in ('page','filter','boss_tab','count','selected')):return False
        if cls.unchanged(before,after):return True
        viewport=VIEWPORTS.get(before.get('page'))
        if viewport is None:return False
        def member_ids(view):
            return [(c.get('slot_id'),c.get('character_id'),c.get('trusted')) for c in view.get('members',())]
        if member_ids(before)!=member_ids(after):return False
        # At a measured endpoint, clipping can change portrait matches without moving the whole row.
        def whole_cards(view):
            bar=view.get('scrollbar',{});position=bar.get('position')
            if (bar.get('visible') is not True or bar.get('can_scroll') is not True
                    or type(position) not in (int,float) or not 0<=position<=1
                    or (position>.02 if direction=='up' else position<.98)):return []
            return [c for c in view.get('cards',()) if c.get('box')
                and viewport[1]<=c['box'][1] and c['box'][1]+c['box'][3]<=viewport[1]+viewport[3]]
        left,right=whole_cards(before),whole_cards(after)
        if not left or len(left)!=len(right):return False
        matched=False
        for a,b in zip(left,right):
            if any(abs(x-y)>6 for x,y in zip(a['box'],b['box'])) or a.get('selected')!=b.get('selected'):return False
            if a.get('trusted') and b.get('trusted'):
                if a['character_id']!=b['character_id']:return False
                matched=True
        return matched

    @staticmethod
    def _effective_edge_matches(before,after,direction):
        """Require the same fully identified layout and thumb at the measured end."""
        page=before.get('page')
        if (page not in ('battle','boss') or before.get('filter')!='EFFECTIVE_EFFECT'
                or any(before.get(k)!=after.get(k) for k in ('page','filter','boss_tab','selected','count'))):
            return False
        positions=[]
        for view in (before,after):
            bar=view.get('scrollbar',{});pos=bar.get('position')
            if (view.get('stable') is not True or bar.get('visible') is not True or bar.get('can_scroll') is not True
                    or type(pos) not in (int,float) or not 0<=pos<=1 or (pos>.02 if direction=='up' else pos<.98)):
                return False
            positions.append(pos)
        if abs(positions[0]-positions[1])>.01:return False
        left,right=before.get('cards',()),after.get('cards',())
        if not left or len(left)!=len(right):return False
        _,top,_,height=VIEWPORTS[page]
        whole=False
        for a,b in zip(left,right):
            if (not a.get('trusted') or not b.get('trusted') or not a.get('character_id')
                    or a['character_id']!=b.get('character_id') or a.get('selected')!=b.get('selected')):return False
            box,other=a.get('box'),b.get('box')
            if not box or not other or len(box)!=4 or len(other)!=4 or any(abs(x-y)>2 for x,y in zip(box,other)):return False
            whole |= top<=box[1] and box[1]+box[3]<=top+height
        return whole

    def scroll_views(self,batch,enter_id,page,observation,direction,*,block_id=None,limit=24,reason='character_list_edge_unknown',verify_effective_edge=False):
        """Yield every settled frame, including the one that confirms the edge."""
        yield observation
        same=0;anchor=observation
        for _ in range(limit):
            previous=observation
            observation=self.move(batch,enter_id,page,previous,direction=direction,block_id=block_id)
            unchanged=self.same_scroll_view(anchor,observation,direction)
            if same and unchanged:unchanged=self.same_scroll_view(previous,observation,direction)
            same=same+1 if unchanged else 0
            if not unchanged:anchor=observation
            yield observation
            if same>=2:return
            if verify_effective_edge and unchanged and self._effective_edge_matches(previous,observation,direction):
                # The first post-swipe capture can show elastic stretch. Confirm on a fresh frame after settling.
                verify_effective_edge=False
                fresh=self.characters.probe(batch,page,roster=self.roster)
                if fresh is None or not fresh.get('stable'):continue
                if any(observation.get(k)!=fresh.get(k) for k in ('page','filter','boss_tab','selected')):
                    raise BatchStopped('character_feedback_unknown')
                yield fresh
                if self._effective_edge_matches(observation,fresh,direction):return
                if not self.same_scroll_view(observation,fresh,direction):
                    same=0;anchor=fresh
                observation=fresh
        raise BatchStopped(reason)

    def edge(self,batch,enter_id,page,observation,direction,*,block_id=None,limit=24,verify_effective_edge=False):
        views = self.scroll_views(batch, enter_id, page, observation, direction,
                                  block_id=block_id, limit=limit, verify_effective_edge=verify_effective_edge)
        for view in views:
            observation = view
        return observation

    def seek(self,batch,enter_id,page,observation,targets,*,block_id=None,filters=()):
        """Upstream missing-role filter order, then ALL and bounded top-to-bottom."""
        wanted=set(targets);filter_order=tuple(dict.fromkeys((*filters,'ALL'))) if page!='roster' else (None,)
        exhausted_filters=[]
        formation=page in ('battle','boss')
        scope=(enter_id,block_id,page,observation.get('boss_tab'))

        def found():
            cards=[c for c in observation['cards'] if c['trusted']]
            if formation and observation.get('boss_tab')!=scope[-1]:raise BatchStopped('boss_team_tab_unknown')
            if formation and observation.get('stable'):
                for card in cards:
                    self.formation_sightings[scope,card['character_id']]=observation['filter']
            return [c for c in cards if c['character_id'] in wanted]
        if matches:=found():return observation,matches

        # Try a previously sighted fallback filter once. Only a fresh hit can select a role.
        if formation and len(wanted)==1:
            hint=self.formation_sightings.pop((scope,next(iter(wanted))),None)
            if hint in filter_order[1:] and hint!=observation['filter']:
                observation=self.move(batch,enter_id,page,observation,filter=hint,block_id=block_id)
                if matches:=found():return observation,matches
        for filter in filter_order:
            if filter is not None and observation['filter']!=filter:
                observation=self.move(batch,enter_id,page,observation,filter=filter,block_id=block_id)
            if matches:=found():return observation,matches
            if formation:
                views = self.scroll_views(batch, enter_id, page, observation, 'up', block_id=block_id)
                for observation in views:
                    if matches:=found():return observation,matches
            else:
                observation=self.edge(batch,enter_id,page,observation,'up',block_id=block_id)

            views = self.scroll_views(batch, enter_id, page, observation, 'down', block_id=block_id)
            for observation in views:
                matches=found()
                if matches:return observation,matches
            exhausted_filters.append(observation.get('filter'))
        raise CharacterNotFound(wanted,observation,exhausted_filters)
