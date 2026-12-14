"""Single private Telegram destination. No webhook or inbound listener."""
from dataclasses import dataclass
import http.client
import json
import logging
import telegram_views as views
from telegram_views import COMMANDS, button
from pathlib import Path
import re
import threading
import time

CONFIG = Path('/etc/i3mation/telegram.json')
KEY = Path('/etc/i3mation/telegram.key')
SEND_LOCK = threading.Lock()
NONCE = re.compile(r'[a-zA-Z0-9_-]{22}')
CALLBACK = re.compile(r'([1-9][0-9]{0,18}):([a-zA-Z0-9_-]{22}):(approved|denied)')
last_attempt = 0


@dataclass(frozen=True)
class ApprovalMessage:
    owner: int
    bot: int
    message_id: int

    def __post_init__(self):
        if any(type(x) is not int or x<=0 for x in (self.owner,self.bot,self.message_id)):
            raise ValueError('Invalid Telegram message identity')


def bot_id(token):
    return int(token.partition(':')[0])


def credentials():
    try:
        token = KEY.read_text().strip()
        owner = json.loads(CONFIG.read_text())['chat_id']
        if type(owner) is int and owner > 0 and re.fullmatch(r'[1-9][0-9]{0,19}:[A-Za-z0-9_-]{35,}', token):
            return token, owner
    except (OSError, ValueError, KeyError, TypeError):
        pass
    raise ValueError('Check Telegram credentials and private chat configuration')


def call(token, method, **payload):
    # Keep credentials out of errors. Never follow redirects or retry an ambiguous POST.
    for attempt in range(2):
        conn = http.client.HTTPSConnection('api.telegram.org', timeout=payload.get('timeout', 0)+10)
        try:
            conn.request('POST', '/bot'+token+'/'+method, json.dumps(payload),
                         {'Content-Type':'application/json'})
            response = conn.getresponse()
            data = json.loads(response.read(1024*1024))
            if response.status == 200 and data.get('ok') is True:
                return data['result']
            delay = data.get('parameters', {}).get('retry_after')
            if response.status == 429 and not attempt and type(delay) is int and 0 < delay <= 5:
                time.sleep(delay)
                continue
        except (OSError, http.client.HTTPException, ValueError, TypeError, KeyError, AttributeError):
            pass
        finally:
            conn.close()
        raise RuntimeError('Telegram request failed. Check bot access and connectivity.')


def send(text, approval=None, *, buttons=None):
    global last_attempt
    token, owner = credentials()
    payload = dict(chat_id=owner, text=text, link_preview_options={'is_disabled':True})
    if buttons:
        payload['reply_markup']={'inline_keyboard':buttons}
    if approval is not None:
        run, nonce = approval
        if type(run) is not int or not 0 < run < 2**63 or not NONCE.fullmatch(nonce):
            raise ValueError('Invalid approval request')
        payload['reply_markup'] = {'inline_keyboard':[[
            {'text':label,'callback_data':f'{run}:{nonce}:{decision}'}
            for label,decision in [('✅ Approve','approved'),('❌ Deny','denied')]
        ]]}
    with SEND_LOCK:
        delay = last_attempt + 1.1 - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        last_attempt = time.monotonic()
        result = call(token, 'sendMessage', **payload)
    if not isinstance(result,dict) or not private_message(result,owner,bot_id(token)):
        raise RuntimeError('Telegram did not confirm the private message')
    if approval is not None:
        return ApprovalMessage(owner,bot_id(token),result['message_id'])
    return result['message_id']


def private_message(message,owner,bot):
    if not isinstance(message,dict):
        return False
    chat=message.get('chat')
    sender=message.get('from')
    return (isinstance(chat,dict) and chat.get('type')=='private' and
            type(chat.get('id')) is int and chat['id']==owner and
            isinstance(sender,dict) and sender.get('is_bot') is True and
            type(sender.get('id')) is int and sender['id']==bot and
            type(message.get('date')) is int and message['date']>0 and
            type(message.get('message_id')) is int and message['message_id']>0)


def callback(store, token, owner, query):
    if not isinstance(query,dict):
        return
    message=query.get('message')
    sender=query.get('from')
    bot=bot_id(token)
    query_id=query.get('id')
    data=query.get('data')
    if (not isinstance(query_id,str) or not 0<len(query_id)<=128 or
            not isinstance(sender,dict) or sender.get('is_bot') is not False or
            type(sender.get('id')) is not int or sender['id']!=owner or
            not private_message(message,owner,bot) or not isinstance(data,str)):
        return
    match=CALLBACK.fullmatch(data)
    if not match:
        return
    run,nonce,decision=match.groups()
    mid=message['message_id']
    result=store.telegram_decide(int(run),nonce,decision,owner,bot,mid)
    if result not in ('approved','denied'):
        explanation={
          'paused':'Schedules are paused or in maintenance. Resume them to approve.',
          'sending':'Telegram is still confirming delivery. Tap again shortly.',
        }.get(result,'This request is no longer active.')
        call(token,'answerCallbackQuery',callback_query_id=query_id,text=explanation,show_alert=True)
        return
    try:
        call(token,'answerCallbackQuery',callback_query_id=query_id,text=result.capitalize())
    finally:
        # Leave the original approval context unchanged and remove only the buttons.
        call(token,'editMessageReplyMarkup',chat_id=owner,message_id=mid,
             reply_markup={'inline_keyboard':[]})


HEARTBEAT = Path('/var/lib/i3mation/telegram-online')


def trigger_name(spec):
    name=spec.removeprefix('telegram:')
    if not re.fullmatch('[a-z][a-z0-9_]{0,31}',name) or name in (*COMMANDS,'start','help'):
        raise ValueError('Choose a unique Telegram command starting with a letter. Use lowercase letters, numbers or underscores.')
    return name


def panel(store,name,page=0,*,edit=None):
    text,rows=views.render(store,name,page)
    if not edit:
        return send(text,buttons=rows)
    token,owner,message=edit
    if (message.get('text')==text and
            message.get('reply_markup',{}).get('inline_keyboard')==rows):
        return
    try:
        call(token,'editMessageText',chat_id=owner,message_id=message['message_id'],
             text=text,reply_markup={'inline_keyboard':rows},link_preview_options={'is_disabled':True})
    except RuntimeError:
        # An older menu may no longer be editable.
        send(text,buttons=rows)


def forwarded(msg):
    return any(field in msg for field in ('forward_origin','forward_date','forward_from',
                                          'sender_chat','via_bot','business_connection_id'))


def review(store, run, owner, bot):
    import secrets
    with store.lock:
        job=store.jobs.get(run)
        if not job or not hasattr(job,'message') or job.state!='waiting':
            return 'Request no longer pending.'
        if job.approval:
            receipt,_=job.approval
            if (receipt.owner,receipt.bot)!=(owner,bot):return 'Request belongs to another pairing.'
        message=job.message
    nonce=secrets.token_urlsafe(16)
    receipt=send('🔐 Approval requested\n\n'+message,(run,nonce))
    with store.lock:
        if store.jobs.get(run) is job and job.state=='waiting':
            store.park(job,receipt,nonce,message)
            return
    return 'Request no longer pending.'


def handle(store, token, owner, update):
    """Accept commands only from the paired human in the paired private chat."""
    query=update.get('callback_query')
    msg=update.get('message')
    src=query or msg
    if type(update.get('update_id')) is not int or type(owner) is not int or owner<=0:return
    if not isinstance(src,dict) or not isinstance(src.get('from'),dict):return
    sender=src.get('from',{})
    if type(sender.get('id')) is not int or sender.get('id')!=owner or sender.get('is_bot') is not False:return
    if query:
        if not private_message(query.get('message'),owner,bot_id(token)):return
        if forwarded(query['message']):return
        data=query.get('data','')
        if not isinstance(data,str) or not query.get('id'):return
        if CALLBACK.fullmatch(data):
            return callback(store,token,owner,query)
    else:
        chat=msg.get('chat',{})
        if not isinstance(chat,dict) or chat.get('type')!='private' or type(chat.get('id')) is not int:return
        if chat['id']!=owner or forwarded(msg):return
        text=msg.get('text')
        if not isinstance(text,str) or not text.strip():return
    # Claim before dispatch. A replay after a restart must not start a second job.
    with store.lock,store.db:
        if not store.db.execute('INSERT OR IGNORE INTO bot_updates VALUES(?,?)',
                                (update['update_id'],int(time.time()))).rowcount:return
        store.db.execute('DELETE FROM bot_updates WHERE seen<?',(int(time.time())-172800,))
    reply=None
    try:
        if query:
            try:call(token,'answerCallbackQuery',callback_query_id=query['id'])
            except RuntimeError:pass
            edit=(token,owner,query['message'])
            if data in COMMANDS:return panel(store,data,edit=edit)
            if data.startswith('device:'):
                from monitors import DEVICE_NAMES
                if data[7:] in DEVICE_NAMES:return panel(store,data,edit=edit)
                return
            match=re.fullmatch(r'(automations|approvals):([0-9]{1,3})',data)
            if match:return panel(store,match[1],int(match[2]),edit=edit)
            match=re.fullmatch(r'review:([0-9]{1,19})',data)
            if match:
                reply=review(store,int(match[1]),owner,bot_id(token))
            else:
                match=re.fullmatch('run:([a-f0-9]{32}):([0-9]{1,18})',data)
                if not match:return
                ident,rev=match.groups()
                flow=next((f for f in store.request({'op':'list'},'bot') if f['id']==ident),None)
                reply=(store.telegram_trigger(flow['cron'][9:],'',(ident,int(rev))) if flow
                       else 'Automation removed.')
        else:
            parts=text.strip().split(maxsplit=1)
            name=parts[0].lower().removeprefix('/').removesuffix('@@@site.bot@@')
            args=parts[1] if len(parts)>1 else ''
            if name=='start':name='menu'
            if not text.strip().startswith('/'):
                name=text.strip().lower()
                if name not in COMMANDS:name='menu'
            if '@' in name:return
            if name in COMMANDS:return panel(store,name)
            if len(args)>500:reply='Limit input to 500 characters.'
            else:reply=store.telegram_trigger(name,args)
    except ValueError:
        reply='Could not start this action. Check Jobs and the workflow settings.'
    if reply:send(reply,buttons=[[button('⚙️ Jobs','jobs'),button('🏠 Menu','menu')]])


def poll(store):
    import os
    offset=0
    failed=False
    registered=None
    while True:
        try:
            token,owner=credentials()
            menu=views.commands(store)
            if registered!=(owner,menu):
                try:
                    call(token,'setMyCommands',scope={'type':'chat','chat_id':owner},commands=menu)
                    registered=(owner,menu)
                except RuntimeError:
                    logging.warning('Unable to register Telegram command menu.')
            updates=call(token,'getUpdates',offset=offset,timeout=25,limit=10,
                         allowed_updates=['message','callback_query'])
            if not isinstance(updates,list):raise RuntimeError('Invalid Telegram update batch')
            HEARTBEAT.write_text(str(os.getpid()))
            failed=False
            for update in updates:
                if not isinstance(update,dict) or type(update.get('update_id')) is not int:continue
                offset=max(offset,update['update_id']+1)
                try:handle(store,token,owner,update)
                except Exception:logging.warning('Telegram could not process an update.')
        except Exception:
            if not failed:logging.warning('Telegram polling unavailable. Check waiting jobs in i3mation.')
            failed=True
            time.sleep(15)
