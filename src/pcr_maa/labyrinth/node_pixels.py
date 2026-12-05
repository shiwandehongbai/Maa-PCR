"""Cached CN labyrinth node and Boss pixel classifier.

Extracted from the autoplay state machine: the full-frame ``collect`` scan and
the fixed-slot local recheck must apply the same independent evidence (masked
NCC, colour, activation, type support), so both live here with one template
cache and one candidate policy. This module only reads 1280x720 BGR frames and
shipped templates; it knows nothing about routes, cursors or native tasks.
"""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import math
import os

import cv2
import numpy as np

from .batch import BatchStopped
from .map_layout import BOSS_ANCHOR_SPECS

_TYPES = {'normal_battle':2,'ex_battle':3,'link':4,'event':5,'relic':6,'shop':7,'boss':8}
# Measured inactive node-body floor. Live area-5 scenery cleared the inactive
# color band (.84) at only .60-.63 masked NCC and was accepted as nodes; the
# pinned node-body templates matched real inactive nodes at >=.917 across all
# captured frames, so require the body floor for inactive non-EX templates.
# EX keeps its calibrated purple fallback and boss is active by definition.
_INACTIVE_NODE_SCORE = .75
# Upstream ships the normal-battle and event bodies under a second `_bottom`
# name, matched through only their top 78% so a platform clipped by the viewport
# bottom still matches. The two local crops were byte-identical tight crops, so
# the loader derives the truncated alias from the one shipped crop instead of
# duplicating the resource; a shipped `_bottom` file is still honoured.
_BOTTOM_ALIAS_TYPES = (2, 5)
_BOTTOM_ALIAS_HEIGHT = .78
# One full-frame scan is dominated by the independent masked-NCC passes for every
# template; they are pure reads of the same frame features, so run them
# concurrently and keep template order when merging. Measured ~2x wall-clock at
# four workers on a 6-core/12-thread host with bit-identical scores; more workers
# only saturated memory bandwidth.
_SCAN_WORKERS = min(4, os.cpu_count() or 1)
# Upstream ignores the artificial alpha-boundary edges: the template interior is
# the alpha mask after a 3x3 cross erosion, and the same kernel is used for every
# node body and 首领 nameplate crop.
_CROSS = np.array([[0,1,0],[1,1,1],[0,1,0]],np.uint8)


def features(image):
    """Luminance plus |central dx|+|central dy|; the two masked-NCC channels."""
    b,g,r=cv2.split(image.astype(np.int32))
    light=((r*299+g*587+b*114+500)//1000).astype(np.float32)
    gradient=np.zeros(light.shape,np.float32)
    gradient[1:-1,1:-1]=np.abs(light[1:-1,2:]-light[1:-1,:-2])+np.abs(light[2:,1:-1]-light[:-2,1:-1])
    return light,gradient


def interior_of(mask):
    """Template interior after the pinned cross erosion of its alpha mask."""
    return cv2.erode(mask.astype(np.uint8),_CROSS)


def masked_ncc(lights,gradients,light,gradient,interior):
    """Per-pixel max of the masked luminance/gradient NCC for one template."""
    scores=np.maximum(cv2.matchTemplate(lights,light,cv2.TM_CCOEFF_NORMED,mask=interior),
        cv2.matchTemplate(gradients,gradient,cv2.TM_CCOEFF_NORMED,mask=interior))
    scores[~np.isfinite(scores)]=-1
    return scores


def anchor_scores(lights,gradients,anchor):
    """One 首领 nameplate's masked NCC map; both channels must agree at .35.

    The anchors are UI glyphs, so a boss sprite never occludes them, but a
    region that only one channel likes is still not a nameplate.
    """
    rgb,mask,light,gradient,interior=anchor
    channels=[cv2.matchTemplate(frame,ref,cv2.TM_CCOEFF_NORMED,mask=interior)
        for frame,ref in ((lights,light),(gradients,gradient))]
    scores=np.maximum(*channels)
    scores[(np.minimum(*channels)<.35)|~np.isfinite(scores)]=-1
    return scores


def colour_score(actual,expected,*,opaque=None,stride=1):
    """1 - mean absolute per-channel difference / 255 over the sampled pixels.

    ``opaque`` restricts the node-body band to its opaque pixels; ``stride=2``
    samples every other row/column as the pinned 首领 anchor check does.
    """
    if stride>1:
        actual=actual[1:-1:stride,1:-1:stride]
        expected=expected[1:-1:stride,1:-1:stride]
    difference=np.abs(actual.astype(np.float32)-expected.astype(np.float32))
    if opaque is not None: difference=difference[opaque]
    return 1-float(np.mean(difference))/255


def match_floor(kind,name):
    """Cheapest masked-NCC score worth scoring for one template.

    Upstream EX has one shared template and its purple fallback; inactive
    bodies only need the .60 candidate floor (the .75 body floor applies later).
    """
    return .20 if kind==3 else .60 if kind==8 or 'inactive' in name else .40


def activation_evidence(name,kind,blue,green,red,h,w):
    """Cyan/purple/platform activation ratios and the active decision.

    These ratios describe actual pixels, never the expected route node type.
    """
    cyan=(blue>=180)&(green>=150)&(blue-red>=55)&(green-red>=25)
    purple=(red>=220)&(blue>=160)&(red-green>=70)&(blue-green>=30)
    cyan_ratio=float(np.mean(cyan));purple_ratio=float(np.mean(purple))
    coverage=float(np.mean(np.mean(cyan,axis=1)>=.08))
    cyan_ratio*=min(1,coverage/.30)
    platform=((blue>=190)&(green>=140)&(red<=170)&(blue-red>=45))[round(h*.65):round(h*.94)]
    platform_ratio=float(np.mean(platform))
    # Maa's existing B-server platform calibration is independent of route/type
    # and survives the pale initial NORMAL frame. The gap .08..20 is unknown;
    # only the measured positive band may supplement upstream's cyan rails.
    platform_active=platform_ratio>=.20
    active=(kind==8 or ('inactive' not in name and
            ((cyan_ratio>=.12 and coverage>=.30) or platform_active))
            or kind==3 and purple_ratio>=.035)
    return dict(cyan_ratio=cyan_ratio,purple_ratio=purple_ratio,coverage=coverage,
        platform_ratio=platform_ratio,platform_active=platform_active,purple=purple,
        active=active)


def ex_activation(blue,green,red,purple,h,w):
    """Upstream EX purple-rail fallback for an active EX candidate.

    Sparse purple rails still require the independent monster/platform checks;
    this is the only acceptance path that may rescue a score below the .40
    active floor, so ``verify_slot`` keeps it out of the fixed-slot policy.
    """
    cb,cg,cr=(v[round(h*.10):round(h*.52),round(w*.22):round(w*.78)] for v in (blue,green,red))
    lb,lg,lr=(v[round(h*.65):round(h*.94),round(w*.10):round(w*.90)] for v in (blue,green,red))
    side=max(8,w*18//100);lower=h*68//100
    rails=np.concatenate((purple[:lower,:side],purple[:lower,-side:]),axis=1)
    activation=np.zeros_like(purple);activation[:,:side]=True;activation[:,-side:]=True;activation[lower:]=True
    # Upstream purple score samples activation rails/platform, not the animated
    # monster and background inside the body.
    return (float(np.mean(purple[activation]))>=.06
        and float(np.mean((cr>=140)&(cb>=90)&(cr-cg>=45)&(cb-cg>=10)))>=.15
        and float(np.mean((lr>=140)&(lb>=90)&(lr-lg>=45)&(lb-lg>=10)))>=.25
        and float(np.mean((cr>=100)&(cr-cg>=30)&(cr-cb>=10)))>=.10
        and float(np.mean(rails))>=.035 and float(np.mean(purple[lower:]))>=.030
        and float(np.mean(np.mean(rails,axis=1)>=.04))>=.22)


def semantic_of(crop):
    """The upstream independent active-icon color decision tree."""
    h,w=crop.shape[:2]
    center=crop[round(h*.10):round(h*.52),round(w*.22):round(w*.78)]
    low=crop[round(h*.65):round(h*.94),round(w*.10):round(w*.90)]
    b,g,r=cv2.split(center.astype(np.int16))
    ratio=lambda value:float(np.mean(value))
    cyan=ratio((b>=150)&(g>=110)&(b-r>=35))
    dark=ratio(np.maximum(np.maximum(b,g),r)<95)
    red=ratio((r>=100)&(r-g>=30)&(r-b>=10))
    magenta=ratio((r>=140)&(b>=90)&(r-g>=45)&(b-g>=10))
    yellow=ratio((r>=140)&(g>=100)&(b<110)&(r-b>=60))
    green=ratio((g>=90)&(g-r>=20)&(g-b>=-30))
    lb,lg,lr=cv2.split(low.astype(np.int16))
    lower=ratio((lr>=140)&(lb>=90)&(lr-lg>=45)&(lb-lg>=10))
    if lower>=.20 and magenta>=.10 and red>=.08:return 3
    if magenta>=.30 and lower<.15:return 4
    if green>=.30 and green>magenta*2:return 7
    if lower>=.20:return 4
    if magenta>=.12 and cyan>=.10:return 4
    if yellow>=.10:return 5
    if cyan>=.30 and dark<.15:return 6
    if dark>=.15 and red>=.015:return 2
    return None


def type_support(templates,image,lights,gradients,box,kind):
    """Pinned upstream classifyNode type-structure check for one inferred type.

    Independent active color may correct geometry only with the inferred type's
    own structural/color support; returns ``(name, score, colour)`` or None.
    """
    x,y,width,height=box
    best=None
    for name,typ,template,mask,interior,light,gradient in templates:
        if typ!=kind or ('inactive' in name and typ not in (3,8)):continue
        h,w=light.shape
        xs=np.clip(np.arange(w)*(width-1)//(w-1),1,width-2)+x
        ys=np.clip(np.arange(h)*(height-1)//(h-1),1,height-2)+y
        score=max(float(cv2.matchTemplate(frame[ys[:,None],xs],ref,
            cv2.TM_CCOEFF_NORMED,mask=interior)[0,0])
            for frame,ref in ((lights,light),(gradients,gradient)))
        if not math.isfinite(score):continue
        crop=image[ys[:,None],xs];a,b=round(.30*h),round(.78*h)
        color=colour_score(crop[a:b],template[a:b],opaque=mask[a:b])
        if best is None or score>best[1]:best=(name,score,color)
    return best if best is not None and best[1]>=.28 and best[2]>=.75 else None


class NodePixels:
    """Cached upstream templates; independent frame classifier with local glow."""
    @staticmethod
    def _bottom(image):
        return image[:round(image.shape[0]*_BOTTOM_ALIAS_HEIGHT)]

    def __init__(self, directory=None):
        root=directory or Path(__file__).resolve().parents[3]/'assets/resource/image/labyrinth/node'
        self.templates=[]
        paths=sorted(Path(root).glob('node_*.png'))
        shipped={path.name for path in paths}
        for path in paths:
            kind=next((v for k,v in _TYPES.items() if path.name.startswith('node_'+k)),None)
            if kind is None: continue
            image=cv2.imdecode(np.frombuffer(path.read_bytes(),np.uint8),cv2.IMREAD_UNCHANGED)
            if image is None: raise BatchStopped('node_resource_invalid')
            # Public pack has already been rescaled from 1080p to Maa 720p.
            if '_bottom' in path.name:
                bodies=[(path.name,self._bottom(image))]
            else:
                bodies=[(path.name,image)]
                if kind in _BOTTOM_ALIAS_TYPES:
                    alias=path.stem+'_bottom.png'
                    if alias not in shipped: bodies.append((alias,self._bottom(image)))
            for name,body in bodies:
                rgb=body[:,:,:3]
                mask=body[:,:,3]>=128 if body.shape[2]==4 else np.ones(rgb.shape[:2],bool)
                # Upstream ignores artificial alpha-boundary edges, and compares
                # both luminance and |central dx|+|central dy| with masked NCC.
                interior=interior_of(mask)
                light,gradient=features(rgb)
                self.templates.append((name,kind,rgb,mask,interior,light,gradient))
        # Boss (8) has no mandatory node-body template: the retired
        # node_boss_yellow/dragon card crops never matched live 720p frames, and
        # the final Boss is located only by the optional tight 首领 nameplate
        # anchors below. A missing anchor must merely disable that platform
        # state, so only the seven real node types are required; 8 is accepted
        # when present.
        if not {2,3,4,5,6,7}<={t[1] for t in self.templates}: raise BatchStopped('node_resources_incomplete')
        # Optional tight 首领 nameplate anchors, one per platform state. Both are
        # UI glyph crops with alpha masks, so a boss sprite never occludes them;
        # final_boss() expands each match back to its measured platform box.
        # Their names intentionally have no node_ prefix so collect() cannot
        # mistake them for map-node templates. A missing anchor only disables
        # that state, never final_boss itself.
        self.boss_anchor_active=self.boss_anchor_inactive=None
        for spec,attribute in ((BOSS_ANCHOR_SPECS[0],'boss_anchor_active'),
                               (BOSS_ANCHOR_SPECS[1],'boss_anchor_inactive')):
            path=Path(root)/spec['template']
            if not path.is_file():continue
            image=cv2.imdecode(np.frombuffer(path.read_bytes(),np.uint8),cv2.IMREAD_UNCHANGED)
            if image is None or image.ndim!=3 or image.shape[2]!=4:raise BatchStopped('node_resource_invalid')
            rgb=image[:,:,:3];mask=image[:,:,3]>=128
            light,gradient=features(rgb)
            interior=interior_of(mask)
            setattr(self,attribute,(rgb,mask,light,gradient,interior))

    @staticmethod
    def _features(image):
        return features(image)

    @staticmethod
    def _frame_scores(lights,gradients,template):
        """One template's full-frame masked NCC map; pure per-frame computation."""
        _,_,_,_,interior,light,gradient=template
        return masked_ncc(lights,gradients,light,gradient,interior)

    @staticmethod
    def _semantic(crop):
        return semantic_of(crop)

    def _type_support(self,image,lights,gradients,box,kind):
        return type_support(self.templates,image,lights,gradients,box,kind)

    def _classify(self,image,lights,gradients,template,score,x,y,*,slot):
        """One accepted candidate from a scored template match, or None.

        ``image`` is the frame the coordinates refer to: the whole scan frame for
        ``collect`` or the small window crop for ``verify_slot``. Both paths share
        the evidence pipeline; they differ only in the pinned policy this method
        keeps explicit: ``slot`` requires an active target and the active colour
        gate, while the full scan also accepts mapped inactive bodies and the
        calibrated EX purple fallback.
        """
        name,kind,rgb,mask,interior,light,gradient=template
        h,w=light.shape
        crop=image[y:y+h,x:x+w]
        a,b=round(.30*h),round(.78*h)
        opaque=mask[a:b]
        if np.count_nonzero(opaque)<40:return None
        color=colour_score(crop[a:b],rgb[a:b],opaque=opaque)
        blue,green,red=cv2.split(crop.astype(np.int16))
        evidence=activation_evidence(name,kind,blue,green,red,h,w)
        active=evidence['active']
        if slot and not active:return None
        semantic=semantic_of(crop) if active and kind!=8 else None
        ex_fallback=False
        if not slot and kind==3 and semantic==3:
            ex_fallback=ex_activation(blue,green,red,evidence['purple'],h,w)
        corrected=(type_support(self.templates,image,lights,gradients,[x,y,w,h],semantic)
            if semantic is not None and semantic!=kind else None)
        if slot:
            # The fixed slot must never accept anything the full scan would not:
            # active floor .40 + active colour .75, and no score rescue.
            accepted=(score>=.40 and color>=.75)
        else:
            floor=.40 if active or kind in (3,8) else _INACTIVE_NODE_SCORE
            threshold=.62 if ex_fallback else .75 if active else .84
            accepted=((score>=floor or ex_fallback) and color>=threshold)
        # Pinned classifyNode 528-530: an active LINK needs its own independent
        # LINK type; scenery with unknown type is not LINK.
        accepted=(accepted and (semantic in (None,kind) or corrected is not None)
            and (not active or kind!=4 or semantic is not None))
        if not accepted:return None
        detected_kind=semantic if corrected is not None else kind
        detected_name,own_score,own_color=corrected or (name,float(score),color)
        return dict(box=[x,y,w,h],block_type=detected_kind,active=bool(active),
            score=float(score),type_score=own_score,color_score=own_color,
            cyan_glow=evidence['cyan_ratio'],purple_glow=evidence['purple_ratio'],
            platform_cyan_ratio=evidence['platform_ratio'],cyan_row_coverage=evidence['coverage'],
            activation_basis='lower_platform_cyan' if evidence['platform_active'] else 'upstream_rails',
            template=detected_name,score_method='upstream opaque-interior gradient/luminance NCC')

    def final_boss(self,image):
        """Final Boss locator over every optional locked/unlocked nameplate anchor.

        Empty when no anchor is loaded or the frame shows no single platform.
        Anchors that describe the same physical platform (e.g. a transition
        frame that matches both) collapse to one match; two distinct platforms
        stay ambiguous and return empty. Each nameplate match is expanded back
        to its measured platform box, so the shared preview click (center x,
        32% height) stays on the nameplate exactly as before.
        """
        anchors=((self.boss_anchor_active,BOSS_ANCHOR_SPECS[0]),
                 (self.boss_anchor_inactive,BOSS_ANCHOR_SPECS[1]))
        if self.boss_anchor_active is None and self.boss_anchor_inactive is None:return []
        features=self._features(image)
        matches=[]
        for anchor,spec in anchors:
            if anchor is not None:
                matches.extend(self._final_boss_anchor(image,features,anchor,spec))
        unique=[]
        for match in sorted(matches,key=lambda m:m['score'],reverse=True):
            x,y,w,h=match['box'];cx,cy=x+w/2,y+h/2
            if any(abs(cx-(u['box'][0]+u['box'][2]/2))<max(16,min(w,u['box'][2])*.30) and
                    abs(cy-(u['box'][1]+u['box'][3]/2))<max(16,min(h,u['box'][3])*.30) for u in unique):
                continue
            unique.append(match)
        # One unambiguous platform only; the box is the node body, so the shared
        # preview click (center x, 32% height) lands on the nameplate area.
        return [[unique[0]]] if len(unique)==1 else []

    def _final_boss_anchor(self,image,features,anchor,spec):
        """Locate one 首领 nameplate state with its tight, alpha-masked glyph crop.

        The nameplate is UI, so a boss sprite never occludes it: the unlocked
        anchor scored 1.0000 across the live animated frames and .9816-.9818 on
        the boss-sprite frames where the retired platform crop fell to
        .8495-.8714. The table's .75 colour gate separates unlocked
        .8655-.8948 (occluded .7918-.8068) from locked .9450-.9711, while the
        cross-state colours stay at .6421-.6986 and are rejected. ``spec``
        expands the nameplate match back to the measured platform box so the
        click point and the route geometry are unchanged.
        """
        rgb,mask,light,gradient,interior=anchor
        h,w=light.shape
        lights,gradients=features
        left,right=round(1280*.10),round(1280*.98)
        top,bottom=round(720*.40),round(720*.76)
        scores=anchor_scores(lights[top:bottom,left:right],gradients[top:bottom,left:right],anchor)
        candidates=[]
        for _ in range(8):
            _,score,_,(px,py)=cv2.minMaxLoc(scores)
            if score<.80:break
            candidates.append((float(score),px+left,py+top))
            dx,dy=math.ceil(w*.65),h
            scores[max(0,py-dy+1):py+dy,max(0,px-dx+1):px+dx]=-1
        matches=[]
        for score,x,y in candidates:
            actual=image[y:y+h,x:x+w]
            color=colour_score(actual,rgb,stride=2)
            cx=x+w/2
            def band(x1,x2,y1,y2):
                a,b=math.floor(cx+w*x1+.5),math.floor(cx+w*x2+.5)
                c,d=math.floor(y+h*y1+.5),math.floor(y+h*y2+.5)
                if a<0 or b>=1280 or c<0 or d>=720:return 0.0
                blue,green,red=cv2.split(image[c:d+1:3,a:b+1:3].astype(np.int16))
                return float(np.mean((red>=130)&(blue>=140)&(red-green>=30)&(blue-green>=35)))
            purple=min(band(-1.35,-.95,-.7,2.6),band(.95,1.35,-.7,2.6),band(-.8,.8,2,3))
            if color>=spec['minimum_colour'] or spec['purple_fallback'] and score>=.80 and purple>=.20:
                dx,dy,width,height=spec['expansion']
                matches.append(dict(box=[x+dx,y+dy,width,height],block_type=8,active=True,score=score,
                    color_score=color,purple_glow=purple,
                    template=spec['template'],activation_basis='boss_nameplate_anchor',
                    score_method='anchored masked gradient/luminance NCC'))
        return matches

    def verify_slot(self,image,kind,left,top,margin=30):
        """Accept the expected active node only inside one fixed slot window.

        Same independent evidence as ``collect`` (masked NCC, colour,
        activation, type support), restricted to the slot hint so a fixed
        coordinate table never needs a full-frame scan. Any disagreement returns
        None and the caller falls back to the full scan.
        """
        if (type(image) is not np.ndarray or image.shape!=(720,1280,3)
                or type(kind) is not int or kind not in (2,3,4,5,6,7)):return None
        templates=[template for template in self.templates if template[1]==kind]
        if not templates:return None
        width=max(template[5].shape[1] for template in templates)
        height=max(template[5].shape[0] for template in templates)
        x0,y0=max(0,left-margin),max(0,top-margin)
        x1,y1=min(1280,left+width+margin),min(720,top+height+margin)
        if x1-x0<width or y1-y0<height:return None
        crop=image[y0:y1,x0:x1]
        lights,gradients=self._features(crop)
        best=None
        for template in templates:
            name,template_kind,_,_,_,light,_=template
            h,w=light.shape
            _,score,_,(x,y)=cv2.minMaxLoc(self._frame_scores(lights,gradients,template))
            if score<match_floor(template_kind,name):continue
            candidate=self._classify(crop,lights,gradients,template,float(score),x,y,slot=True)
            if candidate is None:continue
            candidate['box']=[x0+x,y0+y,w,h]
            if best is None or candidate['score']>best['score']:best=candidate
        return best

    def verify_boss_slot(self,image,left,top,margin=40):
        """Accept a 首领 nameplate only inside one fixed platform window."""
        if type(image) is not np.ndarray or image.shape!=(720,1280,3):return None
        matches=[]
        for anchor,spec in ((self.boss_anchor_active,BOSS_ANCHOR_SPECS[0]),
                            (self.boss_anchor_inactive,BOSS_ANCHOR_SPECS[1])):
            if anchor is None:continue
            rgb,mask,light,gradient,interior=anchor
            h,w=light.shape
            x0,y0=max(0,left-margin),max(0,top-margin)
            x1,y1=min(1280,left+w+margin),min(720,top+h+margin)
            if x1-x0<w or y1-y0<h:continue
            crop=image[y0:y1,x0:x1]
            lights,gradients=self._features(crop)
            _,score,_,(x,y)=cv2.minMaxLoc(anchor_scores(lights,gradients,anchor))
            if score<.80:continue
            color=colour_score(crop[y:y+h,x:x+w],rgb,stride=2)
            if color<.75:continue
            matches.append(dict(box=[x0+x,y0+y,w,h],block_type=8,active=True,
                score=float(score),color_score=color,template=spec['template']))
        if not matches:return None
        best=max(matches,key=lambda match:match['score'])
        cx,cy=best['box'][0]+best['box'][2]/2,best['box'][1]+best['box'][3]/2
        for match in matches:
            if match is best:continue
            if (abs(cx-(match['box'][0]+match['box'][2]/2))>=30
                    or abs(cy-(match['box'][1]+match['box'][3]/2))>=30):return None
        return best

    def collect(self,image):
        if type(image) is not np.ndarray or image.shape!=(720,1280,3): raise BatchStopped('map_frame_unknown')
        lights,gradients=self._features(image)
        # Pinned anchors permit full on-screen crops, including transparent
        # top margins, edge destination columns and lower EX platforms.
        visible=[t for t in self.templates if t[6].shape[0]<=550 and t[6].shape[1]<=1100]
        with ThreadPoolExecutor(max_workers=_SCAN_WORKERS,thread_name_prefix='labyrinth-node-scan') as pool:
            score_maps=list(pool.map(lambda template:self._frame_scores(lights,gradients,template),visible))
        proposals=[]
        for template,scores in zip(visible,score_maps):
            name,kind,_,mask,_,light,_=template
            h,w=light.shape
            # The opaque-body test is template-only, so it can stop the whole
            # peak scan before the first match.
            if np.count_nonzero(mask[round(.30*h):round(.78*h)])<40:continue
            for _ in range(24):
                _,score,_,location=cv2.minMaxLoc(scores)
                # Upstream EX has one shared template and its purple fallback.
                if score<match_floor(kind,name):break
                x,y=location
                candidate=self._classify(image,lights,gradients,template,float(score),x,y,slot=False)
                # Only an accepted crop owns its neighborhood. A rejected NCC
                # maximum must leave nearby independently valid crops searchable.
                if candidate is not None:
                    proposals.append(candidate)
                    scores[max(0,y-70):y+71,max(0,x-70):x+71]=-1
                else:scores[y,x]=-1
        # Pinned classifier priority: a glowing active crop survives a higher
        # scoring inactive/shifted crop; distinct neighboring rows stay apart.
        nodes=[]
        for item in sorted(proposals,key=lambda n:(n['active'],'_active' in n['template'],
                math.floor(n['score']*10+.5),n['cyan_row_coverage'],n['score']),reverse=True):
            x,y,w,h=item['box'];cx,cy=x+w/2,y+h/2
            if any(abs(cx-(n['box'][0]+n['box'][2]/2))<w*1.10 and
                    abs(cy-(n['box'][1]+n['box'][3]/2))<max(h,n['box'][3])*.55 for n in nodes):continue
            nodes.append(item)
        columns=[]
        for n in sorted(nodes,key=lambda n:n['box'][0]+n['box'][2]/2):
            if not columns or abs(n['box'][0]+n['box'][2]/2-
                                  np.mean([v['box'][0]+v['box'][2]/2 for v in columns[-1]]))>90:
                columns.append([n])
            else: columns[-1].append(n)
        for column in columns: column.sort(key=lambda n:n['box'][1]+n['box'][3]/2)
        return columns
