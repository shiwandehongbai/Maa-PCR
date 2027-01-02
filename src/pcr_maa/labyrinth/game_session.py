"""Concrete Maa client navigation for an outer-created untouched protocol run.

The Owner supplies the protocol snapshot/current-block fact, Batch's locked
journal, and stamp callback with its existing capture/binding/frame contract.
Task IDs are native receipt integrity only, never freshness evidence. This
component does not log in to the protocol, enter a run, invite, resume a map,
prove a handoff, or settle any previous unknown consumption.
"""
from copy import deepcopy
from dataclasses import dataclass
import math, time
from .. import native, anchors, ocr_texts, player_log
from .batch import BatchStopped
from .ocr_evidence import remember as _remember_evidence
from .readback import single_task_node
from .interruptions import date_changed_pipeline
from .session import (title_pipeline,title_player_id,notice_pipeline,home_announcement_pipeline,
    resume_home_pipeline,login_stamp_pipeline)
from .profile import PROFILE_NODE,profile_pipeline,profile_player_id,observe_profile
from .snapshots import OpeningSnapshot
from .timing import Timings
from .servers import get_server
from .session import ChannelPrompts
from pathlib import Path
import json

_OPERATIONS=('client_channel_prompt','client_download_retry','client_data_download_confirm',
             'client_return_title','client_title_start','client_stamp_skip','client_notice_close',
             'client_announcement_close','client_open_adventure','client_open_labyrinth',
             'client_open_main_menu','client_open_profile','client_profile_back',
             'client_menu_to_adventure','client_profile_return_title')
# A 98.42 MB prompt was measured on the B-client 11.7.2 startup screen and the
# client needed ~26-29 s to fetch it before its own 数据连接 transition. This is
# a bounded wait, not a download-progress claim; the client may restart itself,
# so only a fresh title/HOME/popup frame ends the window.
_DATA_DOWNLOAD_WAIT_SECONDS=300
# Leave room for recognition and receipt cleanup before a native task deadline.
_AFTER_TITLE_POLL_SECONDS=30
# The SDK reports its own deadline when a task outlives the window it was
# dispatched in (same tuple the shop and game-port polls convert). A window end
# is not a native fault, but nothing else may be swallowed as "still waiting".
_DEADLINE_ERRORS=('Native task exceeded 90 seconds or inspection deadline',
                  'Inspection deadline exceeded before task input',
                  'Context deadline exceeded after synchronous return; outcome unknown')
# Only these sampled startup popups may be closed. Nothing generic is confirmed.
_STARTUP_POPUP_CLOSE={
    'notice':('client_notice_close','LabyClientNoticeCloseOnce'),
    'announcement':('client_announcement_close','LabyClientAnnouncementCloseOnce'),
}
# Each fallback input still requires its existing full native page recognition.
_ALIGAMES_VISUAL_INPUTS=(
    'LabyClientTitleStartOnce','LabyClientNoticeCloseOnce','LabyClientAnnouncementCloseOnce',
    'LabyClientDownloadRetryOnce','LabyClientDataDownloadConfirmOnce',
    'LabyClientHomeToAdventure','LabyClientOpenLabyrinthOnce',
)
_PAGES={
    'disconnect':'LabyDisconnect6002Observed',
    'title':'LabyClientTitleObserved',
    'notice':'LabyClientNoticeObserved',
    'client_home':'LabyClientGameHomeObserved',
    'adventure':'LabyClientAdventureObserved',
    'menu':'LabyClientMainMenuObserved',
    'labyrinth_home':'LabyClientResumeHomeObserved',
}
_MENU_LABELS=(
    ('LabyClientMainMenuTitle','labyrinth.main_menu',[60,0,180,80]),
    ('LabyClientMainMenuProfileLabel','labyrinth.profile.title',[470,235,150,70]),
)


@dataclass(frozen=True)
class ClientSessionFacts:
    page: str
    title_player_id: int
    native: dict
    account_source: str='client_title_ocr'
    handoff_qualified: bool=False
    map_verified: bool=False
    clear_verified: bool=False
    account_native: dict|None=None


def _label(pattern,roi):
    return dict(recognition='OCR',expected=pattern,roi=roi,threshold=.8,
        action='DoNothing',next=[],timeout=1000,pre_delay=0,post_delay=0)


def logged_navigation_pipeline():
    """Shared navigation for an already logged-in client, independent of the account ID."""
    nodes={}
    # Full-text crops avoid detector grouping changing OCR between HOME endpoints.
    shared=json.loads((Path(__file__).resolve().parents[3]/'assets/resource/pipeline/home_text.json').read_text(encoding='utf-8'))
    for name, fields in ocr_texts.expand_pipeline_nodes(shared, source='home_text.json').items():
        shared[name].update(fields)
        shared[name].pop('ocrKey', None)
        shared[name].pop('ocrParams', None)
    nodes.update(deepcopy(shared))
    for local, common, key in (('LabyClientAdventureLabel','HomeAdventureText','home.tab.adventure'),
                          ('LabyClientScheduleLabel','HomeScheduleText','home.tab.schedule'),
                          ('LabyClientGiftLabel','HomeGiftText','home.tab.gift')):
        nodes[local]=deepcopy(shared[common])
        _remember_evidence(local,key)
    # OCR is the primary HOME proof and stays byte-identical to the shared
    # document; `pcr_maa.anchors` adds the home button icon row as the pixel
    # fallback for clients whose recognizer misreads the bottom words. The icon
    # branch only proves the page; input keeps the sampled adventure word box.
    nodes.update(deepcopy(anchors.nodes()))
    home=[anchors.anchor_guard(),'HomeNoKnownLargePanel']
    nodes['LabyClientGameHomeObserved']=dict(recognition='And',all_of=home,
        action='DoNothing',next=[],timeout=5000,pre_delay=0,post_delay=0)
    nodes['LabyClientHomeToAdventure']=dict(recognition='And',all_of=home,
        action='Click',target=[693,685,53,33],max_hit=1,next=[],timeout=3000,rate_limit=250,pre_delay=0,post_delay=0)
    nodes['LabyClientAdventureObserved']=dict(recognition='And',all_of=['LabyAdventureIdentity','LabyDawnEntryLabel'],
        action='DoNothing',next=[],timeout=5000,pre_delay=0,post_delay=0)
    # These menu labels and targets were independently sampled. Menu's bottom
    # adventure word does not pass complete-word OCR, so the sampled icon target
    # is guarded by the two complete Main Menu anchors, never a residual '险'.
    nodes['LabyClientMainMenuButtonText']=_label(ocr_texts.text('labyrinth.main_menu'),[1130,650,150,70])
    _remember_evidence('LabyClientMainMenuButtonText','labyrinth.main_menu')
    # The 新内容 badge can replace the footer label. The exposed crystal tip
    # stays in the same position and supplies its own measured click box.
    nodes['LabyClientMainMenuButtonCrystal']=dict(recognition='TemplateMatch',
        template=['labyrinth/screen_account/adventure_menu_crystal.png'],
        roi=anchors.search_window((1165,631,33,19),3),threshold=.95,
        action='DoNothing',next=[],timeout=1000,pre_delay=0,post_delay=0)
    nodes['LabyClientMainMenuButton']=dict(recognition='Or',
        any_of=['LabyClientMainMenuButtonText','LabyClientMainMenuButtonCrystal'],
        action='DoNothing',next=[],timeout=1000,pre_delay=0,post_delay=0)
    for name,key,roi in _MENU_LABELS:
        nodes[name]=_label(ocr_texts.text(key),roi)
        _remember_evidence(name,key)
    menu=[name for name,_,_ in _MENU_LABELS]
    nodes[_PAGES['menu']]=dict(recognition='And',all_of=menu,
        action='DoNothing',next=[],timeout=3000,pre_delay=0,post_delay=0)
    nodes['LabyClientOpenMainMenuOnce']=dict(recognition='And',
        all_of=['LabyClientMainMenuButton','LabyAdventureIdentity','LabyDawnEntryLabel'],
        action='Click',target=True,max_hit=1,next=[],timeout=3000,rate_limit=250,pre_delay=0,post_delay=0)
    nodes['LabyClientOpenProfileOnce']=dict(recognition='And',all_of=list(reversed(menu)),
        action='Click',target=True,max_hit=1,next=[],timeout=3000,rate_limit=250,pre_delay=0,post_delay=0)
    nodes['LabyClientMenuToAdventureOnce']=dict(recognition='And',all_of=menu,
        action='Click',target=[690,630,85,85],max_hit=1,next=[],timeout=3000,rate_limit=250,
        pre_delay=0,post_delay=0)
    nodes.update(profile_pipeline())
    nodes['LabyClientProfileBackOnce']=dict(deepcopy(nodes[PROFILE_NODE]),
        action='Click',target=[10,10,60,60],max_hit=1,timeout=3000)
    nodes['LabyClientOpenLabyrinthOnce']=dict(recognition='And',all_of=['LabyDawnEntryLabel','LabyAdventureIdentity'],
        action='Click',target=True,max_hit=1,next=[],timeout=3000,rate_limit=250,pre_delay=0,post_delay=0)
    nodes.update(resume_home_pipeline())
    # This component stops at the actual active-run home; map resume is outside.
    nodes.pop('LabyClientResumeHomeDepartOnce')
    return nodes


def _after_title_pages(server):
    # Native Or returns the prefix through the first hit. The reader must use
    # exactly the same ordering as the pipeline, including channel-specific pages.
    names=['LabyDateChangedObserved','LabyDisconnect6002Observed',
           'LabyClientNoticeObserved','LabyClientAnnouncementObserved',
           'LabyClientAfterTitleHomeObserved','LabyClientDownloadErrorObserved',
           'LabyClientDataDownloadObserved']
    if server.channel:names.append('LabyClientTitleObserved')
    if server.server_id=='cn-bilibili':names.append('LabyClientStampObserved')
    return names


def game_session_pipeline(expected_player_id,*,server='cn-bilibili'):
    """Only specific sampled pages; input nodes have no implicit next actions."""
    selected=get_server(server)
    nodes=title_pipeline(expected_player_id)
    # Observe actual title ID independently, then gate Start with the exact
    # expected ID again. Neither observation nor reported ID echoes settings.
    nodes['LabyClientTitlePlayerIdBound']=deepcopy(nodes['LabyClientTitlePlayerId'])
    nodes['LabyClientTitlePlayerId']['expected']=ocr_texts.text('labyrinth.title.player_id_any')
    _remember_evidence('LabyClientTitlePlayerId','labyrinth.title.player_id_any')
    nodes['LabyClientTitleStartOnce']['all_of']=[
        'LabyClientTitlePlayerIdBound' if n=='LabyClientTitlePlayerId' else n
        for n in nodes['LabyClientTitleStartOnce']['all_of']]
    nodes.update(notice_pipeline())
    nodes['LabyClientNoticeObserved']=dict(recognition='And',
        all_of=['LabyClientNoticeTitle','LabyClientNoticeUpdates','LabyClientNoticeCalendar','LabyClientNoticeCloseLabel'],
        action='DoNothing',next=[],timeout=3000,pre_delay=0,post_delay=0)
    nodes.update(home_announcement_pipeline())
    nodes['LabyClientAnnouncementObserved']=dict(recognition='And',
        all_of=['LabyClientAnnouncementTitle','LabyClientAnnouncementActivityLabel','LabyClientAnnouncementCloseLabel'],
        action='DoNothing',next=[],timeout=3000,pre_delay=0,post_delay=0)
    nodes.update(logged_navigation_pipeline())
    nodes['LabyClientProfileReturnTitleOnce']=deepcopy(nodes['LabyDisconnectReturnTitleOnce'])
    readonly=date_changed_pipeline();readonly.pop('LabyDateChangedConfirmOnce');nodes.update(readonly)
    for page,node in _PAGES.items():
        nodes['LabyGameSessionWait_'+page]=dict(recognition='Or',
            any_of=['LabyDateChangedObserved',node],action='DoNothing',next=[],
            timeout=5000,rate_limit=250,pre_delay=0,post_delay=0)
    nodes['LabyClientAfterTitleGiftLabel']=deepcopy(nodes['LabyClientGiftLabel'])
    _remember_evidence('LabyClientAfterTitleGiftLabel','home.tab.gift')
    nodes['LabyClientAfterTitleHomeObserved']=deepcopy(nodes['LabyClientGameHomeObserved'])
    nodes['LabyClientAfterTitleHomeObserved']['all_of']=[
        'LabyClientAfterTitleGiftLabel' if n=='LabyClientGiftLabel' else n
        for n in nodes['LabyClientGameHomeObserved']['all_of']]
    nodes['LabyClientDownloadErrorTitle']=_label(ocr_texts.text('labyrinth.download_error.title'),[480,170,330,60])
    nodes['LabyClientDownloadErrorBody']=_label(ocr_texts.text('labyrinth.download_error.timeout'),[480,310,320,50])
    nodes['LabyClientDownloadRetryLabel']=_label(ocr_texts.text('labyrinth.download_error.retry'),[650,450,275,85])
    _remember_evidence('LabyClientDownloadErrorTitle','labyrinth.download_error.title')
    _remember_evidence('LabyClientDownloadErrorBody','labyrinth.download_error.timeout')
    _remember_evidence('LabyClientDownloadRetryLabel','labyrinth.download_error.retry')
    download=['LabyClientDownloadRetryLabel','LabyClientDownloadErrorTitle','LabyClientDownloadErrorBody']
    nodes['LabyClientDownloadErrorObserved']=dict(recognition='And',all_of=download,
        action='DoNothing',next=[],timeout=3000,pre_delay=0,post_delay=0)
    nodes['LabyClientDownloadRetryOnce']=dict(recognition='And',all_of=download,
        action='Click',target=True,max_hit=1,next=[],timeout=3000,pre_delay=0,post_delay=0)
    # The client's new-data prompt (数据下载 / 即将下载新增数据。(N MB) / 取消 / 确认)
    # is a required client update, not a consumption. It is only reported/filled
    # when all four sampled words are on the same frame; the click target is the
    # 确认 word box (box_index 0), never the title, prompt or 取消.
    # Word boxes and scores were read from the live 1280x720 11.7.2 failure frame:
    # 数据下载 582,179,114,34 (.9988); 即将下载新增数据。542,331,182,19 (.9951);
    # 确认 756,476,61,35 (.9981); 取消 465,479,57,32 (.9997).
    nodes['LabyClientDataDownloadTitle']=_label(ocr_texts.text('labyrinth.data_download.title'),[470,160,340,70])
    nodes['LabyClientDataDownloadPrompt']=_label(ocr_texts.text('labyrinth.data_download.prompt'),[400,290,480,90])
    nodes['LabyClientDataDownloadConfirmLabel']=_label(ocr_texts.text('common.confirm'),[660,440,290,100])
    nodes['LabyClientDataDownloadCancelLabel']=_label(ocr_texts.text('common.cancel'),[400,440,290,100])
    _remember_evidence('LabyClientDataDownloadTitle','labyrinth.data_download.title')
    _remember_evidence('LabyClientDataDownloadPrompt','labyrinth.data_download.prompt')
    _remember_evidence('LabyClientDataDownloadConfirmLabel','common.confirm')
    _remember_evidence('LabyClientDataDownloadCancelLabel','common.cancel')
    data_download=['LabyClientDataDownloadTitle','LabyClientDataDownloadPrompt',
        'LabyClientDataDownloadConfirmLabel','LabyClientDataDownloadCancelLabel']
    nodes['LabyClientDataDownloadObserved']=dict(recognition='And',all_of=data_download,
        action='DoNothing',next=[],timeout=3000,pre_delay=0,post_delay=0)
    nodes['LabyClientDataDownloadConfirmOnce']=dict(recognition='And',
        all_of=['LabyClientDataDownloadConfirmLabel','LabyClientDataDownloadTitle',
                'LabyClientDataDownloadPrompt','LabyClientDataDownloadCancelLabel'],
        action='Click',target=True,max_hit=1,next=[],timeout=3000,pre_delay=0,post_delay=0)
    # The wait is read-only. Each input checks its own full guard on a new frame.
    if selected.server_id=='cn-bilibili':nodes.update(login_stamp_pipeline())
    nodes['LabyGameSessionAfterTitleObserved']=dict(recognition='Or',
        any_of=_after_title_pages(selected),action='DoNothing',next=[],
        timeout=75000,rate_limit=250,pre_delay=0,post_delay=0)
    nodes['LabyGameSessionTitleStabilityWait']=dict(recognition='DirectHit',
        action='DoNothing',next=[],timeout=1000,pre_delay=500,post_delay=0)
    nodes['LabyGameSessionEntryObserved']=dict(recognition='Or',
        any_of=['LabyDateChangedObserved','LabyDisconnect6002Observed','LabyClientTitleObserved',
                'LabyClientGameHomeObserved','LabyClientAdventureObserved'],
        action='DoNothing',next=[],timeout=5000,rate_limit=250,pre_delay=0,post_delay=0)
    # Recovery may spend time on an unrecognized splash, but performs no input
    # while waiting. The old 6002 may remain briefly after Click, so it cannot
    # terminate this wait as a supposed second disconnect. Only Title/HOME
    # completes; an unknown/6002 timeout leaves the recovery intent in flight.
    nodes['LabyGameSessionRecoveryObserved']=dict(recognition='Or',
        any_of=['LabyDateChangedObserved','LabyClientTitleObserved',
                'LabyClientGameHomeObserved'],action='DoNothing',next=[],timeout=30000,
        rate_limit=250,pre_delay=0,post_delay=0)
    if selected.channel:
        nodes['LabyGameSessionColdStartObserved']=dict(recognition='Or',
            any_of=['LabyDateChangedObserved','LabyDisconnect6002Observed','LabyClientTitleObserved',
                'LabyClientGameHomeObserved','LabyClientAdventureObserved'],action='DoNothing',next=[],
            timeout=500,rate_limit=250,pre_delay=0,post_delay=0)
    return nodes


def _box(value):
    return (type(value) is list and len(value)==4 and all(type(v) is int for v in value)
        and value[0]>=0 and value[1]>=0 and value[2]>0 and value[3]>0
        and value[0]+value[2]<=1280 and value[1]+value[3]<=720)


def _root(receipt,name):
    """The single completed node of this task, or an unknown readback.

    `native_ok` is the task status only. A `Shell` action always ACKs because
    adb prints an error and still exits 0, so callers that launch through it
    must also read the action output; this gate cannot stand in for that.
    """
    node=single_task_node(receipt,name)
    if node is None:raise BatchStopped('game_session_readback_unknown')
    return node


class _WaitWindowElapsed(Exception):
    """A channel-server polling window ended with no page of ours on screen.

    Not a stop reason: the caller decides whether the wait may continue inside
    its own budget (the client's data fetch) or has to report an unknown
    readback. Only `_channel_observe` raises it, and only for a clean expiry —
    a receipt whose native proof is incomplete stays
    `BatchStopped('game_session_readback_unknown')`, because retrying that would
    accept a page the SDK never proved.
    """


def _clean_wait_miss(receipt):
    """A read-only page wait that ended with no page, not a broken receipt.

    The proof requires a complete native task whose recognition failed and
    whose action never started. An unfinished task remains an unknown readback.
    """
    proof=receipt.get('native_evidence') or {} if type(receipt) is dict else {}
    return (type(receipt) is dict and receipt.get('native_ok') is False
        and receipt.get('tasker_inited') is True
        and type(receipt.get('task_id')) is int and receipt['task_id']>0
        and type(proof) is dict and proof.get('source')=='native_task_events'
        and proof.get('task_id')==receipt['task_id']
        and proof.get('started') is True and proof.get('finished') is True
        and proof.get('complete') is True and proof.get('recognition_failed') is True
        and proof.get('action_started') is False)


def _readonly_wait_miss(receipt):
    """A read-only startup wait ended without a page; retrying it is safe.

    The protocol launch wait is a passive observation with no input action. A
    timed-out task can leave an incomplete native proof (for example a
    recognition still in flight) while the client is still booting on a
    black/spinner screen; it must not turn the first ten-second sample into an
    immediate fatal readback inside the sixty-second budget. A receipt without
    even a started native task remains an unknown readback and stops at once.
    """
    if (type(receipt) is not dict or receipt.get('native_ok') is not False
            or receipt.get('tasker_inited') is not True
            or type(receipt.get('task_id')) is not int or receipt['task_id'] <= 0):
        return False
    proof = receipt.get('native_evidence') or {}
    return (type(proof) is dict and proof.get('source') == 'native_task_events'
            and proof.get('task_id') == receipt['task_id']
            and proof.get('started') is True and proof.get('action_started') is not True)


class MaaGameSession:
    server=get_server()
    cold_start_required=False
    def __init__(self,tasker,stamp,*,timings=None,server='cn-bilibili'):
        if not callable(stamp):raise ValueError('owner_stamp_required')
        self.tasker,self.stamp=tasker,stamp
        self.timings=timings or Timings();self.used=set();self.blocked=False
        self.creation_operation_id=None;self.opening_snapshot=None
        self.server=get_server(server)
        self.channel_prompts=ChannelPrompts(tasker,stamp,server)
        self.cold_start_required=False

    def _channel_observe(self,batch,entry,*,seconds,startup=None):
        """SDK windows must advance while Unity frames are still unavailable.

        A clean expiry raises `_WaitWindowElapsed` (the caller may retry inside
        its own budget); a receipt whose own proof is incomplete raises
        `game_session_readback_unknown` and must never be retried. The last task
        of a window may straddle its end, where the SDK reports its deadline
        instead; that is this window expiring, not a native failure.
        """
        deadline=min(native.RUN_DEADLINE.get(),native.active_now()+seconds)
        startup_grace = entry == 'LabyGameSessionColdStartObserved' or (
            self.server.server_id == 'cn-aligames' and entry == 'LabyGameSessionRecoveryObserved')
        focus_deadline=min(deadline,native.active_now()+10) if startup_grace else None
        original=self.tasker.resource.get_node_data(entry)
        token=native.RUN_DEADLINE.set(deadline)
        try:
            if not self.tasker.resource.override_pipeline({entry:dict(timeout=500)}):
                raise BatchStopped('game_session_pipeline_unavailable')
            while True:
                self._checkpoint(batch)
                if native.active_now()>=deadline:raise _WaitWindowElapsed()
                snapshot=self.opening_snapshot
                fields=self._fields(snapshot) if snapshot is not None else dict(enter_id=0,protocol_enter_id=0)
                if self.channel_prompts.poll(batch,fields,wait_for_focus_until=focus_deadline,
                        visual_fallback=self.server.server_id=='cn-aligames'):
                    time.sleep(.05);continue
                try:
                    with self.timings.measure('page_wait'):receipt=native.run(self.tasker,entry)
                except RuntimeError as error:
                    if (len(error.args)!=1 or error.args[0] not in _DEADLINE_ERRORS
                            or native.active_now()<deadline):
                        raise
                    raise _WaitWindowElapsed() from None
                self._checkpoint(batch)
                if receipt.get('native_ok') is True:
                    # A page that lands after the window ended is still refused
                    # by the window rule.
                    if native.active_now()>=deadline:raise _WaitWindowElapsed()
                    return receipt
                proof=receipt.get('native_evidence',{})
                if (receipt.get('tasker_inited') is not True or type(receipt.get('task_id')) is not int
                        or proof.get('source')!='native_task_events' or proof.get('task_id')!=receipt['task_id']
                        or proof.get('started') is not True or proof.get('finished') is not True
                        or proof.get('complete') is not True or proof.get('recognition_failed') is not True
                        or proof.get('action_started') is not False):
                    raise BatchStopped('game_session_readback_unknown')
                # The receipt is proved empty before the window may call it an
                # expiry: a broken receipt that returns exactly on the window end
                # is still broken evidence, never a clean wait.
                if native.active_now()>=deadline:raise _WaitWindowElapsed()
                if startup is not None:
                    startup.sample(self.tasker,receipt['task_id'],native.active_now())
        finally:
            native.RUN_DEADLINE.reset(token)
            if original is not None and not self.tasker.resource.override_pipeline({entry:original}):
                raise BatchStopped('game_session_pipeline_unavailable')

    def _checkpoint(self,batch):
        batch.checkpoint()
        if self.blocked:raise BatchStopped('game_session_blocked')
        if getattr(self.tasker,'stopping',False):raise BatchStopped('stopped')

    def _wait(self,batch,page):
        self._checkpoint(batch);entry='LabyGameSessionWait_'+page
        with self.timings.measure('page_wait'):receipt=native.run(self.tasker,entry)
        self._checkpoint(batch);root=_root(receipt,entry);raw=root.get('recognition')
        names=['LabyDateChangedObserved',_PAGES[page]]
        # Native Or includes failed earlier alternatives with box=None.
        if (type(raw) is not list or not 1<=len(raw)<=2
            or any(type(row) is not dict or row.get('algorithm')!='And' for row in raw)
            or [row.get('name') for row in raw]!=names[:len(raw)]
            or any(row.get('box') is not None for row in raw[:-1]) or not _box(raw[-1].get('box'))):
            raise BatchStopped('game_session_readback_unknown')
        if raw[-1]['name']=='LabyDateChangedObserved':raise BatchStopped('date_changed')
        if page=='menu':self._menu(raw[-1].get('detail'))
        return receipt

    def _after_title(self,batch):
        """Two fresh identical popup/Notice/HOME frames; startup budget is shared.

        A new-data prompt (数据下载) is confirmed once as its own durable intent.
        The client then fetches the data on its own, with no page of ours to
        prove; the read-only endpoint is polled in short native windows inside
        one bounded extension, and the normal startup budget restarts once a
        fresh title/HOME/popup frame actually returns.
        """
        self._checkpoint(batch);entry='LabyGameSessionAfterTitleObserved'
        wait='LabyGameSessionTitleStabilityWait'
        names=_after_title_pages(self.server)
        started=native.active_now();owner_deadline=native.RUN_DEADLINE.get()
        startup_seconds=120 if self.server.transient_rotation else 75
        expires=min(owner_deadline,started+startup_seconds)
        # Repeated endpoint reads share the original 75s pipeline budget and
        # preserve the Owner's earlier deadline; native conversion gets 85s max.
        token=native.RUN_DEADLINE.set(min(owner_deadline,started+(startup_seconds if self.server.channel else 85)))
        previous_page=previous_native=wait_native=None;download_retries=0;download_confirms=0
        downloading=False
        last_title_tap=started
        try:
            while True:
                self._checkpoint(batch);remaining=expires-native.active_now()
                if remaining<=0:raise BatchStopped('game_session_readback_unknown')
                # Channels already poll inside their window. Bound each direct
                # SDK read, including when the client fetches its own data.
                window=min(remaining,_AFTER_TITLE_POLL_SECONDS) if downloading or not self.server.channel else remaining
                if not self.tasker.resource.override_pipeline({entry:dict(timeout=max(1,int(window*1000)))}):
                    raise BatchStopped('game_session_pipeline_unavailable')
                if self.server.channel:
                    try:receipt=self._channel_observe(batch,entry,seconds=window)
                    except _WaitWindowElapsed:
                        # Only a clean expiry is retryable, and only while the
                        # client is fetching its own data. An incomplete receipt
                        # is a different signal and still stops below.
                        if not downloading:raise BatchStopped('game_session_readback_unknown') from None
                        self._checkpoint(batch);continue
                else:
                    try:
                        with self.timings.measure('page_wait'):receipt=native.run(self.tasker,entry)
                    except RuntimeError as error:
                        if len(error.args)!=1 or error.args[0] not in _DEADLINE_ERRORS:
                            raise
                        raise BatchStopped('game_session_readback_unknown') from error
                if receipt.get('native_ok') is not True:
                    if not _clean_wait_miss(receipt):raise BatchStopped('game_session_readback_unknown')
                    previous_page=previous_native=wait_native=None
                    self._checkpoint(batch);continue
                self._checkpoint(batch);raw=_root(receipt,entry).get('recognition')
                if (type(raw) is not list or not 1<=len(raw)<=len(names)
                    or any(type(row) is not dict or row.get('algorithm')!='And' for row in raw)
                    or [row.get('name') for row in raw]!=names[:len(raw)]
                    or any(row.get('box') is not None for row in raw[:-1]) or not _box(raw[-1].get('box'))):
                    raise BatchStopped('game_session_readback_unknown')
                hit=raw[-1]['name']
                if downloading and hit!='LabyClientDataDownloadObserved':
                    downloading=False
                    expires=min(owner_deadline,native.active_now()+startup_seconds)
                    native.RUN_DEADLINE.reset(token);token=native.RUN_DEADLINE.set(expires)
                if hit=='LabyDateChangedObserved':raise BatchStopped('date_changed')
                if hit=='LabyDisconnect6002Observed':raise BatchStopped('disconnected')
                if hit=='LabyClientDataDownloadObserved':
                    if native.active_now()>=expires:raise BatchStopped('game_session_readback_unknown')
                    # One completed dialog is one required update; a repeated
                    # prompt is waited on, never clicked again.
                    if download_confirms:continue
                    download_confirms+=1
                    fields=self._fields(self.opening_snapshot,input_node='LabyClientDataDownloadConfirmOnce')
                    def download_send(oid):
                        sent=self._input(batch,'LabyClientDataDownloadConfirmOnce')
                        return self.stamp(operation_id=oid,**fields,input_action_verified=True,
                            client_page_verified=False,native=sent,input_native=sent)
                    batch.transaction('client_data_download_confirm',fields,download_send)
                    expires=max(expires,min(owner_deadline,
                        native.active_now()+_DATA_DOWNLOAD_WAIT_SECONDS))
                    native.RUN_DEADLINE.reset(token);token=native.RUN_DEADLINE.set(expires)
                    downloading=True;previous_page=previous_native=wait_native=None
                    self._checkpoint(batch);continue
                if hit=='LabyClientTitleObserved':
                    if native.active_now()>=expires:raise BatchStopped('game_session_readback_unknown')
                    if native.active_now()-last_title_tap>=5:
                        actual,account_native=self._title(batch,batch.binding.account_id)
                        fields=self._fields(self.opening_snapshot,input_node='LabyClientTitleStartOnce')
                        def title_send(oid):
                            sent=self._input(batch,'LabyClientTitleStartOnce')
                            return self.stamp(operation_id=oid,**fields,title_player_id=actual,
                                account_source='client_title_ocr',account_native=account_native,
                                input_action_verified=True,client_page_verified=False,native=sent,input_native=sent)
                        batch.transaction('client_title_start',fields,title_send)
                        last_title_tap=native.active_now()
                    previous_page=previous_native=wait_native=None
                    with self.timings.measure('page_wait'):wait_native=native.run(self.tasker,wait)
                    self._checkpoint(batch);_root(wait_native,wait)
                    continue
                if hit=='LabyClientDownloadErrorObserved':
                    if native.active_now()>=expires:raise BatchStopped('game_session_readback_unknown')
                    # Retry ACK may leave the old dialog during its closing animation.
                    if download_retries:continue
                    download_retries+=1
                    fields=self._fields(self.opening_snapshot,input_node='LabyClientDownloadRetryOnce')
                    def retry_send(oid):
                        sent=self._input(batch,'LabyClientDownloadRetryOnce')
                        return self.stamp(operation_id=oid,**fields,input_action_verified=True,
                            client_page_verified=False,native=sent,input_native=sent)
                    batch.transaction('client_download_retry',fields,retry_send)
                    previous_page=previous_native=wait_native=None
                    continue
                if native.active_now()>=expires:raise BatchStopped('game_session_readback_unknown')
                page={'LabyClientNoticeObserved':'notice',
                      'LabyClientAnnouncementObserved':'announcement',
                      'LabyClientStampObserved':'stamp',
                      'LabyClientAfterTitleHomeObserved':'client_home'}.get(hit)
                if page is None:raise BatchStopped('game_session_readback_unknown')
                if page==previous_page:
                    receipt['title_stability']=dict(consecutive_frames=2,minimum_interval_ms=500,
                        page=page,previous_native=previous_native,wait_native=wait_native)
                    return page,receipt
                # A different actual page replaces the prior candidate; it can
                # never inherit HOME's stability or permanently skip a popup.
                previous_page,previous_native=page,receipt
                if expires-native.active_now()<.5:raise BatchStopped('game_session_readback_unknown')
                with self.timings.measure('page_wait'):wait_native=native.run(self.tasker,wait)
                self._checkpoint(batch);_root(wait_native,wait)
        finally:native.RUN_DEADLINE.reset(token)

    def _menu(self,rows):
        if (type(rows) is not list or len(rows)!=len(_MENU_LABELS)
            or any(type(row) is not dict for row in rows)
            or [row.get('name') for row in rows]!=[name for name,_,_ in _MENU_LABELS]):
            raise BatchStopped('game_session_readback_unknown')
        for row,(name,key,roi) in zip(rows,_MENU_LABELS):
            detail=row.get('detail');words=detail.get('filtered') if type(detail) is dict else None
            if (row.get('algorithm')!='OCR' or type(words) is not list or len(words)!=1
                or type(words[0]) is not dict or detail.get('best')!=words[0]
                or row.get('box')!=words[0].get('box')
                or not ocr_texts.fullmatches(key,words[0].get('text'))):
                raise BatchStopped('game_session_readback_unknown')
            box=words[0].get('box');score=words[0].get('score')
            if not _box(box) or type(score) not in (int,float):raise BatchStopped('game_session_readback_unknown')
            try:valid=math.isfinite(score) and .8<=score<=1
            except (ValueError,OverflowError):valid=False
            x,y,w,h=box;rx,ry,rw,rh=roi
            if not valid or not (rx<=x and ry<=y and x+w<=rx+rw and y+h<=ry+rh):
                raise BatchStopped('game_session_readback_unknown')

    def _entry(self,batch,*,recovery=False,protocol_start=False):
        self._checkpoint(batch)
        cold=self.cold_start_required
        entry=('LabyGameSessionColdStartObserved' if cold else
            'LabyGameSessionRecoveryObserved' if recovery else 'LabyGameSessionEntryObserved')
        names=['LabyDateChangedObserved','LabyClientTitleObserved','LabyClientGameHomeObserved'] if recovery else [
            'LabyDateChangedObserved','LabyDisconnect6002Observed','LabyClientTitleObserved',
            'LabyClientGameHomeObserved','LabyClientAdventureObserved']
        if cold:names=['LabyDateChangedObserved','LabyDisconnect6002Observed','LabyClientTitleObserved',
            'LabyClientGameHomeObserved','LabyClientAdventureObserved']
        seconds=120 if self.server.transient_rotation else (60 if protocol_start else 30)
        started=native.active_now()
        deadline=min(native.RUN_DEADLINE.get(),started+seconds)
        startup=player_log.ClientStartupFrames(started,seconds) if protocol_start else None
        token=native.RUN_DEADLINE.set(deadline) if recovery else None
        survived=0
        ready=False
        incomplete_reported=False
        try:
            while True:
                if self.server.channel:
                    try:receipt=self._channel_observe(batch,entry,seconds=max(0,deadline-native.active_now()),startup=startup)
                    except _WaitWindowElapsed:raise BatchStopped('game_session_readback_unknown') from None
                else:
                    with self.timings.measure('page_wait'):receipt=native.run(self.tasker,entry)
                self._checkpoint(batch)
                if startup is not None:
                    now=native.active_now()
                    if now>=deadline:raise BatchStopped('game_session_readback_unknown')
                    if not self.server.channel and _readonly_wait_miss(receipt):
                        if _clean_wait_miss(receipt):
                            startup.sample(self.tasker,receipt['task_id'],now)
                        elif not incomplete_reported:
                            incomplete_reported=True
                            player_log.text('协议启动等待的只读回执不完整，继续在启动预算内等待客户端。')
                        continue
                raw=_root(receipt,entry).get('recognition')
                if (type(raw) is not list or not 1<=len(raw)<=len(names)
                    or any(type(row) is not dict or row.get('algorithm')!='And' for row in raw)
                    or [row.get('name') for row in raw]!=names[:len(raw)]
                    or any(row.get('box') is not None for row in raw[:-1]) or not _box(raw[-1].get('box'))):
                    raise BatchStopped('game_session_readback_unknown')
                hit=raw[-1]['name']
                if hit=='LabyDateChangedObserved':raise BatchStopped('date_changed')
                if not cold or hit=='LabyClientTitleObserved':
                    self.cold_start_required=False
                    ready=True
                    return next(page for page,node in _PAGES.items() if node==hit),receipt
                if hit=='LabyDisconnect6002Observed':raise BatchStopped('channel_client_close_failed')
                survived+=1
                if survived>=2:raise BatchStopped('channel_client_close_failed')
        except RuntimeError as error:
            if not recovery or len(error.args)!=1 or error.args[0] not in _DEADLINE_ERRORS:raise
            self._checkpoint(batch)
            raise BatchStopped('game_session_readback_unknown') from error
        finally:
            if token is not None:native.RUN_DEADLINE.reset(token)
            if startup is not None:startup.finish(ready,native.active_now())

    def _title(self,batch,expected):
        # A genuine separately completed native title receipt, not an OR leaf
        # renamed into a receipt. Prevalidate its one actual ID word first.
        self._checkpoint(batch)
        with self.timings.measure('page_wait'):receipt=native.run(self.tasker,'LabyClientTitleObserved')
        self._checkpoint(batch);root=_root(receipt,'LabyClientTitleObserved');raw=root.get('recognition')
        names=['LabyClientTitleLogo','LabyClientTitleStartLabel','LabyClientTitleVersion','LabyClientTitlePlayerId']
        if (type(raw) is not list or len(raw)!=4 or any(type(row) is not dict for row in raw)
            or {row.get('name') for row in raw}!=set(names)):raise BatchStopped('game_session_readback_unknown')
        row=next(row for row in raw if row['name']=='LabyClientTitlePlayerId');detail=row.get('detail')
        words=detail.get('filtered') if type(detail) is dict else None
        if (row.get('algorithm')!='OCR' or type(words) is not list or len(words)!=1
            or type(words[0]) is not dict or detail.get('all')!=words
            or detail.get('best')!=words[0] or row.get('box')!=words[0].get('box')):
            raise BatchStopped('game_account_unknown')
        score=words[0].get('score')
        if type(score) not in (int,float) or not .8<=score<=1 or not math.isfinite(score):
            raise BatchStopped('game_account_unknown')
        try:actual=title_player_id(receipt)
        except (ValueError,TypeError,OverflowError):raise BatchStopped('game_account_unknown') from None
        if actual!=expected:raise BatchStopped('game_account_mismatch')
        return actual,receipt

    def _input(self,batch,node):
        self._checkpoint(batch)
        if self.server.server_id in ('cn-aligames','cn-vivo','cn-4399'):
            match,blocked=self.channel_prompts._read(batch,visual_fallback=node in _ALIGAMES_VISUAL_INPUTS)
            if match is not None or blocked:raise BatchStopped('channel_login_prompt_changed')
            self._checkpoint(batch)
        # Called only inside a newly journaled transaction after duplicate/unknown
        # gates. Maa's max_hit is global to Context, so scope its reset to this
        # one navigation node for this new intent, never to a business budget.
        with self.timings.measure('page_wait'):receipt=native.run(self.tasker,node,reset_hits=(node,))
        self._checkpoint(batch);root=_root(receipt,node);action=root.get('action')
        if (type(action) is not dict or action.get('name')!=node
            or action.get('success') is not True):
            raise BatchStopped('game_session_input_unknown')
        return receipt

    def _fields(self,snapshot,**extra):
        fields=dict(enter_id=snapshot.enter_id,protocol_enter_id=snapshot.enter_id,**extra)
        if self.server.channel:fields.update(server=self.server.server_id,package=self.server.package)
        if self.creation_operation_id is not None:fields['creation_operation_id']=self.creation_operation_id
        return fields

    def restore_new_opening(self,batch,snapshot,*,current_block_id,creation_operation_id=None):
        """Caller supplies the actual protocol position and the Owner's retained ENTER or untouched-opening read.

        Internal transaction stamps use the Owner callback unchanged. The
        returned facts deliberately lack Batch/Acquisition handoff fields,
        verified/frame/binding, guild/difficulty, and full-map/clear claims.
        """
        batch.checkpoint()
        if (type(snapshot) is not OpeningSnapshot or (current_block_id is not None and type(current_block_id) is not int)
            or current_block_id!=snapshot.protocol_current_block_id
            or type(snapshot.account_id) is not int or snapshot.account_id!=batch.binding.account_id
            or type(snapshot.enter_id) is not int or snapshot.enter_id<=0):
            raise BatchStopped('game_session_new_opening_required')
        if current_block_id not in (None,0):
            require=getattr(batch.port,'require_created_opening',None)
            if not callable(require):raise BatchStopped('game_session_new_opening_required')
            require(snapshot,batch=batch)
            if current_block_id!=snapshot.initial_start_block_id:raise BatchStopped('game_session_new_opening_required')
        if creation_operation_id is not None:
            require=getattr(batch.port,'require_created_opening',None)
            if not callable(require) or type(creation_operation_id) is not str or not creation_operation_id:
                raise BatchStopped('game_session_new_opening_required')
            require(snapshot,batch=batch)
            creation=getattr(batch.port,'creations',{}).get(snapshot.enter_id)
            if type(creation) is not dict or creation.get('operation_id')!=creation_operation_id:
                raise BatchStopped('game_session_new_opening_required')
        try:
            last=batch.journal.last_event()
            attempted=batch.journal.any_event(
                lambda event: event.get('operation') in _OPERATIONS
                and event.get('enter_id',event.get('protocol_enter_id'))==snapshot.enter_id
                and (creation_operation_id is None or event.get('creation_operation_id')==creation_operation_id))
        except Exception:raise BatchStopped('game_session_journal_unknown') from None
        if last and last['state']=='in_flight':raise BatchStopped('blocked_in_flight')
        key=(snapshot.enter_id,creation_operation_id)
        if key in self.used or attempted:
            raise BatchStopped('game_session_already_attempted')
        self._checkpoint(batch);self.used.add(key);self.creation_operation_id=creation_operation_id;self.opening_snapshot=snapshot
        try:
            pipeline=game_session_pipeline(batch.binding.account_id,server=self.server.server_id)
            if not self.tasker.resource.override_pipeline(pipeline):raise BatchStopped('game_session_pipeline_unavailable')
            initial,_=self._entry(batch)
            if initial=='disconnect':
                return self._recover(batch,snapshot,'client_return_title','LabyDisconnectReturnTitleOnce')
            if initial in ('client_home','adventure'):
                return self._logged(batch,snapshot,initial,recovered=False)
            return self._from_title(batch,snapshot,initial)
        except BaseException:
            self.blocked=True
            raise

    def _from_title(self,batch,snapshot,initial,*,actual=None,account_native=None):
        """Click ACK and its fresh page follow-up have different postconditions.

        A startup wait cannot turn a confirmed Click into an unknown input. Each
        sampled startup page has its own durable intent. HOME is re-verified
        before the next click. If a popup covers HOME inside a click window, only
        positive not-sent evidence allows one bounded re-observation and retry.
        """
        plan=(
            ('client_return_title','LabyDisconnectReturnTitleOnce','title'),
            ('client_title_start','LabyClientTitleStartOnce','startup_home'),
            ('client_open_adventure','LabyClientHomeToAdventure','adventure'),
            ('client_open_labyrinth','LabyClientOpenLabyrinthOnce','labyrinth_home'),
        )
        if initial=='title':
            if account_native is None:
                actual,account_native=self._title(batch,batch.binding.account_id)
                batch.observation(self.stamp(source='maa',**self._fields(snapshot),
                    session_page='title',title_player_id=actual,account_source='client_title_ocr',
                    native=account_native,account_native=account_native))
            plan=plan[1:]
        result=None
        for operation,node,page in plan:
            self._checkpoint(batch)
            if page=='startup_home':
                result=self._startup_home(batch,snapshot,actual,account_native,start=True)
                continue
            fields=self._fields(snapshot,navigation_target=page,input_node=node)
            def send(oid,node=node,fields=fields):
                sent=self._input(batch,node)
                account={} if actual is None else dict(title_player_id=actual,
                    account_source='client_title_ocr',account_native=account_native)
                return self.stamp(operation_id=oid,**fields,**account,
                    input_action_verified=True,client_page_verified=False,native=sent,input_native=sent)
            try:
                clicked=batch.transaction(operation,fields,send)
            except BatchStopped as error:
                # Native proof says this click was never dispatched, so a fresh
                # observation may close only a sampled popup and retry once.
                if operation!='client_open_adventure' or error.args!=('native_input_not_sent',):raise
                self._startup_home(batch,snapshot,actual,account_native,start=False)
                self._checkpoint(batch)
                clicked=batch.transaction(operation,fields,send)
            self._checkpoint(batch)
            if page=='title':
                observed_page='title';observed=self._wait(batch,page)
                actual,observed=self._title(batch,batch.binding.account_id);account_native=observed
            else:
                observed_page=page;observed=self._wait(batch,page)
            if actual is None:raise BatchStopped('game_account_unknown')
            self._checkpoint(batch)
            result=batch.observation(self.stamp(operation_id=clicked['operation_id'],**fields,
                session_page=observed_page,title_player_id=actual,account_source='client_title_ocr',
                account_native=account_native,input_action_verified=True,client_page_verified=True,
                native=observed,input_native=clicked['input_native']),**fields,client_page_verified=True)
        return ClientSessionFacts('labyrinth_home',actual,result['native'],account_native=account_native)

    def _startup_page_stamp(self,clicked,fields,actual,account_native,page,observed):
        return self.stamp(operation_id=clicked['operation_id'],**fields,session_page=page,
            title_player_id=actual,account_source='client_title_ocr',account_native=account_native,
            input_action_verified=True,client_page_verified=True,native=observed,
            input_native=clicked['input_native'])

    def _startup_step(self,batch,snapshot,operation,node,actual,account_native,*,target='client_home'):
        """Settle the click first. Only two new, stable frames can prove its destination."""
        fields=self._fields(snapshot,navigation_target=target,input_node=node)
        def send(oid):
            sent=self._input(batch,node)
            return self.stamp(operation_id=oid,**fields,title_player_id=actual,
                account_source='client_title_ocr',account_native=account_native,
                input_action_verified=True,client_page_verified=False,native=sent,input_native=sent)
        clicked=batch.transaction(operation,fields,send)
        self._checkpoint(batch)
        page,observed=self._after_title(batch)
        self._checkpoint(batch)
        result=batch.observation(self._startup_page_stamp(clicked,fields,actual,account_native,page,observed),
            **fields,client_page_verified=True)
        return page,result

    def _startup_home(self,batch,snapshot,actual,account_native,*,start):
        """Start once or re-observe after a proven unsent HOME click.

        The sampled Bilibili stamp board precedes the first loading screen.
        Never skip it on re-entry, after a popup, or twice. The two existing
        HOME popups retain their combined limit of two closes.
        """
        if actual is None:raise BatchStopped('game_account_unknown')
        owner=native.RUN_DEADLINE.get()
        token=native.RUN_DEADLINE.set(min(owner,native.active_now()+(120 if start else 60)))
        try:
            def step(operation,node,**options):
                return self._startup_step(batch,snapshot,operation,node,actual,account_native,**options)
            if start:
                page,result=step('client_title_start','LabyClientTitleStartOnce',
                    target='notice_or_client_home')
                if page=='stamp' and self.server.server_id=='cn-bilibili':
                    page,result=step('client_stamp_skip','LabyClientStampSkipOnce')
            else:
                self._checkpoint(batch)
                page,_=self._after_title(batch)
                self._checkpoint(batch)
                result=None
            for _ in range(2):
                if page=='client_home':return result
                close=_STARTUP_POPUP_CLOSE.get(page)
                if close is None:raise BatchStopped('game_session_readback_unknown')
                page,result=step(*close)
            if page!='client_home':raise BatchStopped('game_session_readback_unknown')
            return result
        finally:native.RUN_DEADLINE.reset(token)

    def _navigate(self,batch,snapshot,operation,node,page,*,actual=None,account_native=None):
        fields=self._fields(snapshot,session_page=page)
        def send(oid):
            sent=self._input(batch,node)
            return self.stamp(operation_id=oid,**fields,native=sent,input_native=sent,input_action_verified=True,client_page_verified=False)
        clicked=batch.transaction(operation,fields,send)
        observed=self._wait(batch,page);self._checkpoint(batch)
        account={} if actual is None else dict(title_player_id=actual,
            account_source='client_profile_ocr',account_native=account_native)
        return batch.observation(self.stamp(operation_id=clicked['operation_id'],**fields,**account,native=observed,input_native=clicked['input_native'],client_page_verified=True),**fields)

    def _recover(self,batch,snapshot,operation,node):
        fields=self._fields(snapshot)
        def recovery_send(oid):
            sent=self._input(batch,node)
            return self.stamp(operation_id=oid,**fields,native=sent,input_native=sent,input_action_verified=True)
        clicked=batch.transaction(operation,fields,recovery_send)
        page,observed=self._entry(batch,recovery=True);account={}
        if page=='title':
            uid,observed=self._title(batch,batch.binding.account_id)
            account=dict(title_player_id=uid,account_source='client_title_ocr',account_native=observed)
        self._checkpoint(batch)
        restored=batch.observation(self.stamp(operation_id=clicked['operation_id'],**fields,**account,session_page=page,
            native=observed,input_native=clicked['input_native']),**fields)
        if restored['session_page']=='title':
            return self._from_title(batch,snapshot,'title',actual=restored['title_player_id'],
                account_native=restored['account_native'])
        return self._logged(batch,snapshot,'client_home',recovered=True)

    def _logged(self,batch,snapshot,initial,*,recovered):
        if initial=='client_home':
            self._navigate(batch,snapshot,'client_open_adventure','LabyClientHomeToAdventure','adventure')
        self._navigate(batch,snapshot,'client_open_main_menu','LabyClientOpenMainMenuOnce','menu')
        fields=self._fields(snapshot)
        actual=None;account_native=None
        def profile_send(oid):
            sent=self._input(batch,'LabyClientOpenProfileOnce')
            return self.stamp(operation_id=oid,**fields,native=sent,input_native=sent,input_action_verified=True)
        clicked=batch.transaction('client_open_profile',fields,profile_send)
        def profile_readback():
            nonlocal actual,account_native
            try:
                self._checkpoint(batch)
                observed=observe_profile(self.tasker,stopped=batch.stopped,timeout=10)
                self._checkpoint(batch)
            except (ValueError,TypeError,OverflowError):
                raise BatchStopped('game_account_unknown') from None
            except BatchStopped as error:
                if str(error)!='disconnected':raise
                # The observer's exception carries no receipt. Read 6002 again
                # independently before settling only this navigation outcome.
                observed=self._wait(batch,'disconnect')
                return self.stamp(operation_id=clicked['operation_id'],**fields,session_page='disconnect',
                    native=observed,input_native=clicked['input_native'])
            try:actual=profile_player_id(observed)
            except (ValueError,TypeError,OverflowError):raise BatchStopped('game_account_unknown') from None
            if actual!=batch.binding.account_id:raise BatchStopped('game_account_mismatch')
            account_native=observed
            return self.stamp(operation_id=clicked['operation_id'],**fields,session_page='profile',title_player_id=actual,
                account_source='client_profile_ocr',account_native=observed,native=observed,input_native=clicked['input_native'])
        profile=batch.observation(profile_readback(),**fields)
        if profile['session_page']=='disconnect':
            if recovered:raise BatchStopped('disconnected')
            return self._recover(batch,snapshot,'client_profile_return_title','LabyClientProfileReturnTitleOnce')
        self._navigate(batch,snapshot,'client_profile_back','LabyClientProfileBackOnce','menu',
            actual=actual,account_native=account_native)
        self._navigate(batch,snapshot,'client_menu_to_adventure','LabyClientMenuToAdventureOnce','adventure',
            actual=actual,account_native=account_native)
        final=self._navigate(batch,snapshot,'client_open_labyrinth','LabyClientOpenLabyrinthOnce','labyrinth_home',
            actual=actual,account_native=account_native)
        return ClientSessionFacts('labyrinth_home',actual,final['native'],
            account_source='client_profile_ocr',account_native=account_native)
