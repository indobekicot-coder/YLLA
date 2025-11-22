import signal
import sys
import threading
import time
from collections import deque

import discum

from conf import TOKEN, TO_CHANNEL, FROM_CHANNELS, Verbose

# Timing configuration
INTER_MESSAGE_DELAY = 1.0       # seconds between consecutive forwards when queued
IDLE_SLEEP = 0.2                # sleep when queue is empty
ATTACHMENT_PRE_DELAY = 0.5      # pause before uploading attachments
ATTACHMENT_BETWEEN_DELAY = 2.0  # pause between sending multiple attachments
EMBED_MESSAGE_DELAY = 1.0       # pause after sending an embed description
SEND_ERROR_BACKOFF = 5.0        # seconds before retrying a failed send

# Gateway reconnect/backoff
RECONNECT_BACKOFF_START = 5     # initial reconnect delay in seconds
RECONNECT_BACKOFF_MAX = 300     # max reconnect backoff in seconds

bot = discum.Client(token=TOKEN, log=False)

# queue item: (to_channel, msg, attachments, embeds, planned_time)
send_queue = deque()
send_lock = threading.Lock()
last_send_time = 0.0  # timestamp of last successful send (seconds since epoch)


def sigint_handler(signum, frame):
    print('Stop pressing the CTRL+C!')
    sys.exit(1)


signal.signal(signal.SIGINT, sigint_handler)


def sender_worker():
    """
    Worker thread that sends queued messages.

    Behavior:
      - Waits until each item's planned_time.
      - Ensures at least INTER_MESSAGE_DELAY between consecutive sends (extra guard).
      - Adds conservative pauses around file/embed sending to reduce rate pressure.
    """
    global last_send_time
    while True:
        item = None
        with send_lock:
            if send_queue:
                item = send_queue.popleft()
        if not item:
            time.sleep(IDLE_SLEEP)
            continue

        to_channel, msg, attachments, embeds, planned_time = item

        # Ensure we respect both the planned_time and minimum inter-message spacing
        send_at = planned_time
        if last_send_time:
            send_at = max(send_at, last_send_time + INTER_MESSAGE_DELAY)

        now = time.time()
        if send_at > now:
            time.sleep(send_at - now)

        try:
            bot.sendMessage(str(to_channel), msg)
            # small pause before sending files to help avoid rate spikes
            if attachments:
                time.sleep(ATTACHMENT_PRE_DELAY)
                for attachment in attachments:
                    # attachments can be dicts (from m['attachments']) or url strings
                    url = attachment.get('url') if isinstance(attachment, dict) else attachment
                    try:
                        bot.sendFile(str(to_channel), url, True)
                        if Verbose:
                            print("> + attachment {}".format(url))
                    except Exception as e:
                        print("Attachment send error:", e)
                    # wait more between file uploads
                    time.sleep(ATTACHMENT_BETWEEN_DELAY)
            if embeds:
                for embed in embeds:
                    image = embed.get('image', {}).get('url', None)
                    desc = embed.get('description', None)
                    if image:
                        try:
                            bot.sendFile(str(to_channel), image, True)
                            if Verbose:
                                print("> + embed {}".format(image))
                        except Exception as e:
                            print("Embed image send error:", e)
                        time.sleep(ATTACHMENT_BETWEEN_DELAY)
                    elif desc:
                        bot.sendMessage(str(to_channel), desc)
                        if Verbose:
                            print("> + embed {}".format(desc))
                        time.sleep(EMBED_MESSAGE_DELAY)

            last_send_time = time.time()
            if Verbose:
                print("\t> forwarded.")
        except Exception as e:
            # On error, requeue the message with a small backoff
            print("Send exception:", e)
            with send_lock:
                send_queue.append((to_channel, msg, attachments, embeds, time.time() + SEND_ERROR_BACKOFF))
            time.sleep(SEND_ERROR_BACKOFF)


# Start the sender worker thread
threading.Thread(target=sender_worker, daemon=True).start()


@bot.gateway.command
def helloworld(resp):
    global last_send_time
    if resp.event.ready_supplemental:  # ready_supplemental is sent after ready
        user = bot.gateway.session.user
        print("Logged in as {}#{}".format(user['username'], user['discriminator']))
    if resp.event.message:
        m = resp.parsed.auto()
        guildID = m['guild_id'] if 'guild_id' in m else None  # because DMs are technically channels too
        channelID = m['channel_id']
        username = m['author']['username']
        discriminator = m['author']['discriminator']
        content = m['content']
        attachments = m.get('attachments', [])
        embeds = m.get('embeds', [])

        try:
            serverName = bot.gateway.session.guild(guildID).name
            channelName = bot.gateway.session.guild(guildID).channels[channelID]['name']
        except Exception:
            serverName = ""
            channelName = ""

        # Normalize types
        channelID = int(channelID)

        # Only forward messages from FROM_CHANNELS
        if channelID not in FROM_CHANNELS:
            return

        # Avoid forwarding our own messages (prevents loops)
        try:
            if m['author']['id'] == bot.gateway.session.user['id']:
                return
        except Exception:
            # if something goes wrong checking author id, proceed cautiously
            pass

        if Verbose:
            print("> {} | {} | {}#{} | {}".format(serverName, channelName, username, discriminator, content))

        # Build forwarded message
        msg = f'🤖{username}\n'
        msg += content

        # Determine planned_time for this message:
        # - If queue is empty and last_send_time is either 0 or older than INTER_MESSAGE_DELAY,
        #   send immediately (planned_time = now).
        # - Otherwise, schedule so each queued message is at least INTER_MESSAGE_DELAY after
        #   the last planned send (or last actual send).
        now = time.time()
        with send_lock:
            if send_queue:
                # take last planned_time from the tail of the queue
                last_planned = send_queue[-1][4]
            else:
                last_planned = last_send_time

            if (not send_queue) and (last_planned == 0 or (now - last_planned) >= INTER_MESSAGE_DELAY):
                planned_time = now  # send immediately
            else:
                # ensure spacing of INTER_MESSAGE_DELAY after last_planned
                planned_time = max(now, last_planned + INTER_MESSAGE_DELAY)

            send_queue.append((TO_CHANNEL, msg, attachments, embeds, planned_time))

        if Verbose:
            print("> queued for forwarding at {:.3f}".format(planned_time))


if __name__ == '__main__':
    # Add exponential backoff on gateway restart to avoid frequent identify storms
    delay = RECONNECT_BACKOFF_START
    while True:
        try:
            bot.gateway.run(auto_reconnect=True)
            delay = RECONNECT_BACKOFF_START
        except Exception as e:
            print('Found Exception:', e)
            print(f'Sleeping {delay} seconds before restart')
            time.sleep(delay)
            delay = min(delay * 2, RECONNECT_BACKOFF_MAX)  # cap backoff
        print('Restart')