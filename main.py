import os
import json
import time
import threading
import pickle
import logging
import gdown
from telegram import Update, ReplyKeyboardMarkup, ReplyKeyboardRemove
from telegram.ext import (
    Updater,
    CommandHandler,
    MessageHandler,
    Filters,
    ConversationHandler,
    CallbackContext,
)
from google_auth_oauthlib.flow import InstalledAppFlow
from google.auth.transport.requests import Request
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

# --- CONFIGURATION ---
BOT_TOKEN = "8598041078:AAFfACv-qzcwNOOGtB-azgVRvqewXrMttHM" # आपका हार्डकोडेड टोकन

logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s', level=logging.INFO
)
logger = logging.getLogger(__name__)

SECRETS, LINKS, TITLE, DESC, HASHTAGS, INTERVAL, DELETE_CONFIRM = range(7)

CONFIG_FILE = 'config.json'
STATE_FILE = 'state.json'
CREDENTIALS_FILE = 'yt_credentials.pickle'
LINKS_FILE = 'links.txt'

upload_thread = None
stop_event = threading.Event()

# --- Helper Functions ---

def load_config():
    if os.path.exists(CONFIG_FILE):
        with open(CONFIG_FILE, 'r') as f:
            return json.load(f)
    return {}

def save_config(data):
    current = load_config()
    current.update(data)
    with open(CONFIG_FILE, 'w') as f:
        json.dump(current, f, indent=4)

def load_state():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, 'r') as f:
            return json.load(f)
    return {"last_index": -1}

def save_state(index):
    with open(STATE_FILE, 'w') as f:
        json.dump({"last_index": index}, f)

def get_admin_id():
    conf = load_config()
    return conf.get('admin_id')

def check_admin(func):
    def wrapper(update: Update, context: CallbackContext, *args, **kwargs):
        user_id = update.effective_user.id
        admin_id = get_admin_id()
        if admin_id is None or user_id == admin_id:
            return func(update, context, *args, **kwargs)
        else:
            update.message.reply_text("⛔ Unauthorized access.")
            return ConversationHandler.END
    return wrapper

# --- YouTube Auth Logic (RENDER Optimized) ---

def get_authenticated_service():
    """Handles YouTube OAuth using InstalledAppFlow's Local Server/Browser flow, reading secrets from ENV."""
    credentials = None
    if os.path.exists(CREDENTIALS_FILE):
        with open(CREDENTIALS_FILE, 'rb') as token:
            credentials = pickle.load(token)

    if not credentials or not credentials.valid:
        if credentials and credentials.expired and credentials.refresh_token:
            credentials.refresh(Request())
        else:
            # RENDER: CLIENT_SECRETS_JSON Environment Variable से डेटा पढ़ें
            secrets_data = os.environ.get('CLIENT_SECRETS_JSON')
            if not secrets_data:
                # यदि ENV Variable नहीं मिला, तो यह Render पर Fatal Error होगी
                raise EnvironmentError("Missing CLIENT_SECRETS_JSON environment variable. Please set it in Render dashboard.")

            secrets_dict = json.loads(secrets_data)
            
            # flow को JSON डिक्शनरी से सीधे बनाएँ (फाइल की जरूरत नहीं)
            flow = InstalledAppFlow.from_client_secrets_config(
                secrets_dict,
                scopes=['https://www.googleapis.com/auth/youtube.upload']
            )
            
            print("\n" + "="*50)
            print("Action Required: A browser window will open for authorization.")
            print("="*50 + "\n")
            
            # RENDER के लिए: run_local_server का उपयोग करें
            credentials = flow.run_local_server(port=0) 

        with open(CREDENTIALS_FILE, 'wb') as token:
            pickle.dump(credentials, token)

    return build('youtube', 'v3', credentials=credentials)

# --- Other Functions (Download, Upload, Worker Job - Same as before) ---

def download_video(url, index):
    try:
        output_filename = f"video_{index}.mp4"
        file_path = gdown.download(url, output_filename, quiet=False, fuzzy=True)
        return file_path
    except Exception as e:
        logger.error(f"Download error: {e}")
        return None

def upload_to_youtube(file_path, title, desc, tags):
    youtube = get_authenticated_service()
    
    body = {
        'snippet': {
            'title': title,
            'description': desc,
            'tags': tags,
            'categoryId': '22'
        },
        'status': {
            'privacyStatus': 'public',
            'selfDeclaredMadeForKids': False
        }
    }

    media = MediaFileUpload(file_path, chunksize=-1, resumable=True)
    request = youtube.videos().insert(part=','.join(body.keys()), body=body, media_body=media)
    
    response = None
    while response is None:
        status, response = request.next_chunk()
        if status:
            print(f"Uploaded {int(status.progress() * 100)}%")
    
    return response.get('id')

def worker_job(context: CallbackContext):
    logger.info("Worker thread started.")
    config = load_config()
    admin_id = config.get('admin_id')
    
    while not stop_event.is_set():
        try:
            config = load_config()
            state = load_state()
            current_index = state['last_index'] + 1
            
            if not os.path.exists(LINKS_FILE):
                context.bot.send_message(admin_id, "❌ Error: links.txt not found.")
                break
                
            with open(LINKS_FILE, 'r') as f:
                links = [l.strip() for l in f.readlines() if l.strip()]
            
            if current_index >= len(links):
                context.bot.send_message(admin_id, "🎉 All videos uploaded! Stopping worker.")
                break

            url = links[current_index]
            
            context.bot.send_message(admin_id, f"📥 Downloading Video #{current_index + 1}...")
            file_path = download_video(url, current_index + 1)
            
            if not file_path:
                context.bot.send_message(admin_id, f"❌ Failed to download Video #{current_index + 1}. Retrying in 5 mins.")
                time.sleep(300)
                continue

            context.bot.send_message(admin_id, f"📤 Uploading to YouTube...")
            
            title = config.get('title_tmpl', 'Short #{num}').replace('{num}', str(current_index + 1))
            desc = config.get('desc_tmpl', 'Video #{num}').replace('{num}', str(current_index + 1))
            tags = config.get('hashtags', '').split()
            
            vid_id = upload_to_youtube(file_path, title, desc, tags)
            
            link = f"https://youtube.com/shorts/{vid_id}"
            context.bot.send_message(admin_id, f"✅ Success! Uploaded: {link}")
            
            save_state(current_index)
            
            if config.get('delete_after', False):
                if os.path.exists(file_path):
                    os.remove(file_path)
            
            interval_hours = float(config.get('interval', 12))
            logger.info(f"Sleeping for {interval_hours} hours...")
            
            sleep_seconds = interval_hours * 3600
            slept = 0
            while slept < sleep_seconds and not stop_event.is_set():
                time.sleep(10)
                slept += 10
                
        except Exception as e:
            logger.error(f"Worker Error: {e}")
            context.bot.send_message(admin_id, f"⚠️ Error in worker: {str(e)}\nRetrying in 5 mins.")
            time.sleep(300)

# --- Telegram Handlers (Same as before) ---

def start(update: Update, context: CallbackContext):
    user_id = update.effective_user.id
    config = load_config()
    
    if 'admin_id' not in config:
        save_config({'admin_id': user_id})
        update.message.reply_text(f"👑 Admin ID set to {user_id}.")
    elif config['admin_id'] != user_id:
        update.message.reply_text("⛔ You are not the admin.")
        return ConversationHandler.END

    update.message.reply_text(
        "⚙️ **Setup Wizard**\nUpload `client_secrets.json` now (Though data is read from Render ENV).",
        parse_mode='Markdown'
    )
    return SECRETS

def receive_secrets(update: Update, context: CallbackContext):
    # यह स्टेप सिर्फ कन्वर्सेशन को आगे बढ़ाने के लिए है
    update.message.reply_text("✅ Secrets received! (Make sure to set CLIENT_SECRETS_JSON in Render ENV)\n\nNow upload `links.txt` (One link per line).")
    return LINKS

def receive_links(update: Update, context: CallbackContext):
    file = update.message.document.get_file()
    file.download(LINKS_FILE)
    update.message.reply_text("✅ Links saved!\n\nEnter Title Template (use {num} for numbering).")
    return TITLE

def receive_title(update: Update, context: CallbackContext):
    save_config({'title_tmpl': update.message.text})
    update.message.reply_text("Enter Description Template (use {num} for numbering):")
    return DESC

def receive_desc(update: Update, context: CallbackContext):
    save_config({'desc_tmpl': update.message.text})
    update.message.reply_text("Enter Hashtags (space separated):")
    return HASHTAGS

def receive_hashtags(update: Update, context: CallbackContext):
    save_config({'hashtags': update.message.text})
    update.message.reply_text("Enter Upload Interval (hours):")
    return INTERVAL

def receive_interval(update: Update, context: CallbackContext):
    try:
        val = float(update.message.text)
        save_config({'interval': val})
        update.message.reply_text("Delete file after upload? (yes/no):")
        return DELETE_CONFIRM
    except ValueError:
        update.message.reply_text("Please enter a valid number.")
        return INTERVAL

def receive_delete(update: Update, context: CallbackContext):
    text = update.message.text.lower()
    save_config({'delete_after': 'yes' in text})
    update.message.reply_text("✅ Setup Complete! Use /start_upload to begin.")
    return ConversationHandler.END

def cancel(update: Update, context: CallbackContext):
    update.message.reply_text("❌ Setup canceled.")
    return ConversationHandler.END

@check_admin
def start_upload(update: Update, context: CallbackContext):
    global upload_thread, stop_event
    
    if upload_thread and upload_thread.is_alive():
        update.message.reply_text("⚠️ Worker is already running.")
        return

    stop_event.clear()
    
    try:
        update.message.reply_text("🔑 Checking YouTube Authentication... A browser will open for authorization.")
        # यह फंक्शन ENV से Secrets पढ़ेगा
        get_authenticated_service() 
    except Exception as e:
        update.message.reply_text(f"⚠️ Auth Error: {e}\nCheck the Render logs!")
        return

    upload_thread = threading.Thread(target=worker_job, args=(context,))
    upload_thread.start()
    update.message.reply_text("🚀 Upload Worker Started!")

@check_admin
def stop_upload(update: Update, context: CallbackContext):
    global stop_event
    stop_event.set()
    update.message.reply_text("🛑 Stopping worker...")

def main():
    updater = Updater(BOT_TOKEN)
    dispatcher = updater.dispatcher

    conv_handler = ConversationHandler(
        entry_points=[CommandHandler('start', start)],
        states={
            SECRETS: [MessageHandler(Filters.document, receive_secrets)],
            LINKS: [MessageHandler(Filters.document, receive_links)],
            TITLE: [MessageHandler(Filters.text & ~Filters.command, receive_title)],
            DESC: [MessageHandler(Filters.text & ~Filters.command, receive_desc)],
            HASHTAGS: [MessageHandler(Filters.text & ~Filters.command, receive_hashtags)],
            INTERVAL: [MessageHandler(Filters.text & ~Filters.command, receive_interval)],
            DELETE_CONFIRM: [MessageHandler(Filters.text & ~Filters.command, receive_delete)],
        },
        fallbacks=[CommandHandler('cancel', cancel)],
    )

    dispatcher.add_handler(conv_handler)
    dispatcher.add_handler(CommandHandler('start_upload', start_upload))
    dispatcher.add_handler(CommandHandler('stop_upload', stop_upload))

    print(f"Bot Started on Token: {BOT_TOKEN[:10]}...")
    updater.start_polling()
    updater.idle()

if __name__ == '__main__':
    main()