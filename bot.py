import logging
import sqlite3
import json
from datetime import datetime
import asyncio
import random

from aiogram import Bot, Dispatcher, F, types
from aiogram.filters import Command
from openai import OpenAI

API_TOKEN = ''
OPENAI_API_KEY = ''
ADMIN_USER_ID =    # Telegram ID

logging.basicConfig(level=logging.INFO)

bot = Bot(token=API_TOKEN)
dp = Dispatcher()
client = OpenAI(api_key=OPENAI_API_KEY)

# --- Инициализация БД ---
conn = sqlite3.connect('chat_messages.db')
cursor = conn.cursor()
cursor.execute('''
    CREATE TABLE IF NOT EXISTS messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        chat_id INTEGER,
        chat_title TEXT,
        user_id INTEGER,
        username TEXT,
        date TIMESTAMP,
        message_text TEXT
    )
''')
conn.commit()

def save_message(message: types.Message):
    cursor.execute(
        'INSERT INTO messages (chat_id, chat_title, user_id, username, date, message_text) VALUES (?, ?, ?, ?, ?, ?)',
        (message.chat.id, message.chat.title, message.from_user.id, message.from_user.username or '', message.date, message.text or '')
    )
    conn.commit()

# Сохраняет новые сообщения только из групп
@dp.message(F.chat.type.in_({"group", "supergroup"}))
async def handle_message(message: types.Message):
    save_message(message)

MAX_MESSAGES_PER_BATCH = 500  # Кол-во сообщений в одном batch для анализа
MAX_RETRIES = 5
BASE_RETRY_WAIT = 1  # секунда

async def call_openai_api_with_retry(messages_batch: list, prompt: str) -> str:
    system_prompt = "Ты анализируешь сообщения клиентов и менеджеров. Вот данные переписки:"
    retry_wait = BASE_RETRY_WAIT

    for attempt in range(MAX_RETRIES):
        try:
            response = client.chat.completions.create(
                model="gpt-4o",
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": f"{prompt}\n\n{json.dumps(messages_batch, ensure_ascii=False, indent=2)}"}
                ],
                max_tokens=1500,
                temperature=0.5,
            )
            return response.choices[0].message.content
        except Exception as e:
            logging.warning(f"OpenAI API error on attempt {attempt+1}/{MAX_RETRIES}: {e}")
            if attempt == MAX_RETRIES - 1:
                raise
            jitter = random.uniform(0, 0.5)
            await asyncio.sleep(retry_wait + jitter)
            retry_wait *= 2
    return ""

# Команда /analyze, доступная только администратору в личке
@dp.message(Command("analyze"), F.chat.type == "private")
async def analyze_command(message: types.Message):
    if message.from_user.id != ADMIN_USER_ID:
        await message.reply("У вас нет доступа к этой команде.")
        return

    await message.reply(
        "Отправьте диапазон дат и промпт в формате:\n"
        "`YYYY-MM-DD YYYY-MM-DD | Ваш промпт для анализа`\n"
        "Пример:\n"
        "2025-01-01 2025-01-10 | Проанализируй сообщения по настроению",
        parse_mode="Markdown"
    )

# Обработка запроса анализа в личных сообщениях от администратора
@dp.message(F.chat.type == "private")
async def process_analysis_request(message: types.Message):
    if message.from_user.id != ADMIN_USER_ID:
        return

    if message.text and '|' in message.text:
        try:
            date_range, prompt = message.text.split('|', 1)
            date_range = date_range.strip()
            prompt = prompt.strip()
            start_date_str, end_date_str = date_range.split()
            start_date = datetime.strptime(start_date_str, '%Y-%m-%d')
            end_date = datetime.strptime(end_date_str, '%Y-%m-%d')
        except Exception:
            await message.reply("Неверный формат. Попробуйте ещё раз.")
            return

        cursor.execute('''
            SELECT chat_title, username, date, message_text
            FROM messages
            WHERE date BETWEEN ? AND ?
            ORDER BY date ASC
        ''', (start_date, end_date))

        rows = cursor.fetchall()
        if not rows:
            await message.reply("По вашему запросу сообщений не найдено.")
            return

        # Разбиваем сообщения на чанки для поэтапной обработки
        chunks = [rows[i:i + MAX_MESSAGES_PER_BATCH] for i in range(0, len(rows), MAX_MESSAGES_PER_BATCH)]

        all_responses = []
        for chunk in chunks:
            messages_for_analysis = [
                {
                    "chat_title": row[0],
                    "username": row[1],
                    "date": row[2],
                    "text": row[3]
                }
                for row in chunk
            ]
            try:
                analysis_result = await call_openai_api_with_retry(messages_for_analysis, prompt)
            except Exception as e:
                await message.reply(f"Ошибка при обращении к OpenAI: {e}")
                return

            all_responses.append(analysis_result)
            # Пауза между запросами для уменьшения нагрузки на API
            await asyncio.sleep(1)

        final_answer = "\n\n---\n\n".join(all_responses)
        await message.reply(f"Результат анализа:\n\n{final_answer}")

async def main():
    logging.info("Запуск бота...")
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
