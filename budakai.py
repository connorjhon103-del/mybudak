import os
import shutil
import zipfile
import sqlite3
import telebot
import google.generativeai as genai
from telebot.types import Message
from dotenv import load_dotenv

# ==========================================
# 1. KONFIGURASI KEAMANAN
# ==========================================
# (Opsional) Menggunakan .env lebih aman, tapi kamu bisa langsung menaruhnya di sini
load_dotenv()
TELEGRAM_TOKEN = "8"
GEMINI_API_KEY = ""
YOUR_TELEGRAM_ID = 

# ==========================================
# 2. SETUP DATABASE & OTAK AI
# ==========================================
db = sqlite3.connect("bot_memory.db", check_same_thread=False)
cursor = db.cursor()
# Memperbaiki tabel agar lebih lengkap
cursor.execute("""
    CREATE TABLE IF NOT EXISTS history 
    (id INTEGER PRIMARY KEY AUTOINCREMENT, role TEXT, message TEXT)
""")
db.commit()

genai.configure(api_key=GEMINI_API_KEY)

# Instruksi agar bot paham bahwa dia sedang membedah file programming
instruksi_ahli = "Kamu adalah Senior Developer AI. Tugasmu membedah isi file ZIP (kode sumber), mencari bug, menjelaskan cara kerjanya, dan memberikan solusi kode yang lebih baik."

model = genai.GenerativeModel(
    'gemini-2.5-flash', # Model stabil dan cepat
    system_instruction=instruksi_ahli
)
chat_session = model.start_chat(history=[])

bot = telebot.TeleBot(TELEGRAM_TOKEN)

# ==========================================
# 3. FUNGSI PENDUKUNG (ANTI-ERROR)
# ==========================================
def split_and_send(chat_id, text, reply_to_message_id=None):
    """Mencegah Error 400 Telegram (Pesan Terlalu Panjang)"""
    MAX_LENGTH = 4000
    for i in range(0, len(text), MAX_LENGTH):
        bot.send_message(chat_id, text[i:i+MAX_LENGTH], reply_to_message_id=reply_to_message_id)

def log_ke_database(role, text):
    """Menyimpan riwayat untuk audit"""
    try:
        cursor.execute("INSERT INTO history (role, message) VALUES (?, ?)", (role, text))
        db.commit()
    except Exception as e:
        print(f"Peringatan Database: {e}")

def ekstrak_dan_baca_zip(file_path, extract_to="temp_unzip"):
    """Membaca ZIP dengan batasan agar tidak melebihi Limit Token Google"""
    if os.path.exists(extract_to): 
        shutil.rmtree(extract_to, ignore_errors=True)
    os.makedirs(extract_to, exist_ok=True)
    
    with zipfile.ZipFile(file_path, 'r') as zip_ref:
        zip_ref.extractall(extract_to)
    
    isi_teks = ""
    MAX_CHAR_LIMIT = 250000 # Batas aman pembacaan file
    
    for root, _, files in os.walk(extract_to):
        for file in files:
            # Diperluas agar bisa membaca file web (.html, .css)
            if file.endswith(('.txt', '.py', '.json', '.md', '.js', '.html', '.css')):
                file_path_full = os.path.join(root, file)
                try:
                    # Menggunakan errors='replace' agar tidak crash jika ada karakter aneh
                    with open(file_path_full, 'r', encoding='utf-8', errors='replace') as f:
                        konten = f.read()
                        tambahan = f"\n\n--- FILE: {file} ---\n{konten}"
                        
                        # Mencegah crash kepenuhan token
                        if len(isi_teks) + len(tambahan) > MAX_CHAR_LIMIT:
                            isi_teks += "\n\n--- [PERINGATAN SISTEM: Beberapa file tidak dibaca karena isi ZIP terlalu besar] ---"
                            return isi_teks
                        
                        isi_teks += tambahan
                except Exception as e:
                    isi_teks += f"\n\n--- [GAGAL MEMBACA: {file} | Error: {str(e)}] ---\n"
    return isi_teks

# ==========================================
# 4. HANDLER UTAMA
# ==========================================
@bot.message_handler(content_types=['document', 'text'])
def main_handler(message: Message):
    # KUNCI KEAMANAN: Orang lain yang chat bot ini tidak akan dibalas
    if message.chat.id != YOUR_TELEGRAM_ID: 
        bot.reply_to(message, "⛔ Akses Ditolak! Anda tidak memiliki otorisasi.")
        return

    try:
        # SKENARIO 1: JIKA USER MENGIRIM FILE
        if message.content_type == 'document':
            if not message.document.file_name.endswith('.zip'):
                bot.reply_to(message, "⚠️ Bot ini hanya memproses file berekstensi .zip!")
                return
                
            # Loading screen
            msg_loading = bot.reply_to(message, "📥 Mengunduh file ZIP...")
            bot.send_chat_action(message.chat.id, 'upload_document')
            
            # Proses Download
            file_info = bot.get_file(message.document.file_id)
            downloaded_file = bot.download_file(file_info.file_path)
            with open("temp.zip", "wb") as f: 
                f.write(downloaded_file)
            
            bot.edit_message_text("⚙️ Mengekstrak dan Menganalisa kode...", chat_id=message.chat.id, message_id=msg_loading.message_id)
            
            # Proses Baca & Tanya AI
            isi = ekstrak_dan_baca_zip("temp.zip")
            
            if not isi.strip():
                bot.edit_message_text("⚠️ File ZIP kosong atau tidak berisi file teks/kode yang valid.", chat_id=message.chat.id, message_id=msg_loading.message_id)
            else:
                log_ke_database("user", f"Mengirim file: {message.document.file_name}")
                
                response = chat_session.send_message(f"Tolong analisa arsitektur dan isi kode dari file ZIP ini:\n{isi}")
                log_ke_database("bot", response.text)
                
                # Hapus pesan loading dan kirim hasil
                bot.delete_message(chat_id=message.chat.id, message_id=msg_loading.message_id)
                split_and_send(message.chat.id, response.text, reply_to_message_id=message.message_id)

        # SKENARIO 2: JIKA USER MENGIRIM TEKS BIASA
        elif message.content_type == 'text':
            bot.send_chat_action(message.chat.id, 'typing')
            log_ke_database("user", message.text)
            
            response = chat_session.send_message(message.text)
            log_ke_database("bot", response.text)
            
            split_and_send(message.chat.id, response.text, reply_to_message_id=message.message_id)

    # Menangani error khusus bawaan AI Google (misal: membahas hal terlarang)
    except genai.types.generation_types.StopCandidateException:
        bot.reply_to(message, "🛡️ AI menolak menjawab karena terkena filter keamanan Google.")
        
    # Menangkap seluruh error agar bot tidak pernah mati
    except Exception as e:
        bot.reply_to(message, f"🚨 Terjadi Kesalahan Sistem:\n`{str(e)}`", parse_mode='Markdown')
        
    finally:
        # Blok FINALLY menjamin file sampah PASTI dihapus, meskipun bot mengalami error di tengah jalan
        if os.path.exists("temp.zip"): os.remove("temp.zip")
        if os.path.exists("temp_unzip"): shutil.rmtree("temp_unzip", ignore_errors=True)

if __name__ == "__main__":
    print("=========================================")
    print("🚀 SISTEM ULTIMATE ON | ANTI-ERROR READY ")
    print("=========================================")
    # Menambahkan perlindungan agar polling bot tidak gampang terputus jika internet jelek
    bot.infinity_polling(timeout=60, long_polling_timeout=60, allowed_updates=['message'])