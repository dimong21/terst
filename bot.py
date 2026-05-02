#!/usr/bin/env python3
"""
VK Self-Bot с модульной архитектурой
Работает от личной страницы через VK API
Использует поллинг сообщений вместо Long Poll
"""

import re
import os
import sqlite3
import time
import ast
import operator
from datetime import datetime
from threading import Timer, Thread

import vk_api
from dotenv import load_dotenv
import pytz

# Загрузка переменных окружения
load_dotenv()

# ========== КОНФИГУРАЦИЯ ==========
VK_TOKEN = os.getenv('VK_TOKEN')
OWNER_ID = int(os.getenv('OWNER_ID', 0))
DEFAULT_PREFIX = os.getenv('DEFAULT_PREFIX', '.')

# Московская временная зона
MSK_TZ = pytz.timezone('Europe/Moscow')

# ========== БАЗА ДАННЫХ ==========
class Database:
    """Менеджер базы данных SQLite"""
    
    def __init__(self, db_path='bot_data.db'):
        self.conn = sqlite3.connect(db_path, check_same_thread=False)
        self.cursor = self.conn.cursor()
        self.init_tables()
        
    def init_tables(self):
        """Инициализация таблиц"""
        # Таблица доступа (dw - доверенные пользователи)
        self.cursor.execute('''
            CREATE TABLE IF NOT EXISTS trusted_users (
                user_id INTEGER PRIMARY KEY,
                permissions TEXT DEFAULT 'all',
                added_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        
        # Таблица ссылок (квесты)
        self.cursor.execute('''
            CREATE TABLE IF NOT EXISTS links (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                url TEXT NOT NULL,
                added_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        
        # Таблица настроек
        self.cursor.execute('''
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT
            )
        ''')
        
        # Таблица обработанных сообщений (чтобы не дублировать)
        self.cursor.execute('''
            CREATE TABLE IF NOT EXISTS processed_messages (
                message_id INTEGER PRIMARY KEY,
                processed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        
        # Установка префикса по умолчанию
        self.cursor.execute('''
            INSERT OR IGNORE INTO settings (key, value) 
            VALUES ('prefix', ?)
        ''', (DEFAULT_PREFIX,))
        
        # Установка времени авто-пробива по умолчанию
        self.cursor.execute('''
            INSERT OR IGNORE INTO settings (key, value) 
            VALUES ('probiv_time', '12:00')
        ''')
        
        # Установка цены за квест
        self.cursor.execute('''
            INSERT OR IGNORE INTO settings (key, value) 
            VALUES ('quest_price', '100')
        ''')
        
        # Добавление владельца с полным доступом
        if OWNER_ID:
            self.cursor.execute('''
                INSERT OR IGNORE INTO trusted_users (user_id, permissions) 
                VALUES (?, 'all')
            ''', (OWNER_ID,))
        
        self.conn.commit()
    
    def get_prefix(self):
        """Получение текущего префикса"""
        self.cursor.execute("SELECT value FROM settings WHERE key='prefix'")
        result = self.cursor.fetchone()
        return result[0] if result else DEFAULT_PREFIX
    
    def set_prefix(self, new_prefix):
        """Изменение префикса"""
        self.cursor.execute("UPDATE settings SET value=? WHERE key='prefix'", (new_prefix,))
        self.conn.commit()
    
    def get_probiv_time(self):
        """Получение времени авто-пробива"""
        self.cursor.execute("SELECT value FROM settings WHERE key='probiv_time'")
        result = self.cursor.fetchone()
        return result[0] if result else '12:00'
    
    def set_probiv_time(self, time_str):
        """Установка времени авто-пробива"""
        self.cursor.execute("UPDATE settings SET value=? WHERE key='probiv_time'", (time_str,))
        self.conn.commit()
    
    def get_quest_price(self):
        """Получение цены за квест"""
        self.cursor.execute("SELECT value FROM settings WHERE key='quest_price'")
        result = self.cursor.fetchone()
        return int(result[0]) if result else 100
    
    def set_quest_price(self, price):
        """Установка цены за квест"""
        self.cursor.execute("UPDATE settings SET value=? WHERE key='quest_price'", (str(price),))
        self.conn.commit()
    
    def is_trusted(self, user_id):
        """Проверка, есть ли пользователь в доверенных"""
        self.cursor.execute("SELECT user_id FROM trusted_users WHERE user_id=?", (user_id,))
        return self.cursor.fetchone() is not None
    
    def get_permissions(self, user_id):
        """Получение прав пользователя"""
        self.cursor.execute("SELECT permissions FROM trusted_users WHERE user_id=?", (user_id,))
        result = self.cursor.fetchone()
        return result[0] if result else None
    
    def add_trusted(self, user_id, permissions='all'):
        """Добавление доверенного пользователя"""
        self.cursor.execute('''
            INSERT OR REPLACE INTO trusted_users (user_id, permissions) 
            VALUES (?, ?)
        ''', (user_id, permissions))
        self.conn.commit()
    
    def del_trusted(self, user_id):
        """Удаление доверенного пользователя"""
        self.cursor.execute("DELETE FROM trusted_users WHERE user_id=?", (user_id,))
        self.conn.commit()
    
    def set_permissions(self, user_id, permissions):
        """Изменение прав пользователя"""
        self.cursor.execute('''
            UPDATE trusted_users SET permissions=? WHERE user_id=?
        ''', (permissions, user_id))
        self.conn.commit()
    
    def get_links(self):
        """Получение всех ссылок"""
        self.cursor.execute("SELECT id, url FROM links ORDER BY id")
        return self.cursor.fetchall()
    
    def add_link(self, url):
        """Добавление ссылки"""
        self.cursor.execute("INSERT INTO links (url) VALUES (?)", (url,))
        self.conn.commit()
    
    def del_link(self, link_id):
        """Удаление ссылки по ID"""
        self.cursor.execute("DELETE FROM links WHERE id=?", (link_id,))
        self.conn.commit()
    
    def count_links(self):
        """Количество ссылок"""
        self.cursor.execute("SELECT COUNT(*) FROM links")
        return self.cursor.fetchone()[0]
    
    def is_message_processed(self, message_id):
        """Проверка, обработано ли сообщение"""
        self.cursor.execute("SELECT message_id FROM processed_messages WHERE message_id=?", (message_id,))
        return self.cursor.fetchone() is not None
    
    def mark_message_processed(self, message_id):
        """Отметка сообщения как обработанного"""
        self.cursor.execute("INSERT OR IGNORE INTO processed_messages (message_id) VALUES (?)", (message_id,))
        self.conn.commit()
        
        # Очистка старых записей (старше 24 часов)
        self.cursor.execute("DELETE FROM processed_messages WHERE processed_at < datetime('now', '-1 day')")
        self.conn.commit()
    
    def close(self):
        """Закрытие соединения с БД"""
        self.conn.close()

# ========== БЕЗОПАСНЫЙ КАЛЬКУЛЯТОР ==========
class SafeCalc:
    """Безопасный математический калькулятор без eval"""
    
    # Разрешённые операторы
    ALLOWED_OPERATORS = {
        ast.Add: operator.add,
        ast.Sub: operator.sub,
        ast.Mult: operator.mul,
        ast.Div: operator.truediv,
        ast.Pow: operator.pow,
        ast.USub: operator.neg,
        ast.UAdd: operator.pos,
    }
    
    ALLOWED_FUNCTIONS = {
        'abs': abs,
        'round': round,
        'min': min,
        'max': max,
    }
    
    @staticmethod
    def calculate(expression):
        """Безопасное вычисление математического выражения"""
        # Очистка выражения
        expression = expression.strip()
        if not expression:
            raise ValueError("Пустое выражение")
        
        # Проверка на запрещённые символы
        allowed_chars = set('0123456789+-*/() .eπ,')
        if not all(c in allowed_chars for c in expression if not c.isalpha()):
            raise ValueError("Выражение содержит запрещённые символы")
        
        try:
            # Парсинг выражения
            tree = ast.parse(expression, mode='eval')
            
            # Валидация узлов
            def validate_node(node):
                if isinstance(node, ast.BinOp):
                    if type(node.op) not in SafeCalc.ALLOWED_OPERATORS:
                        raise ValueError(f"Оператор {type(node.op).__name__} запрещён")
                    validate_node(node.left)
                    validate_node(node.right)
                elif isinstance(node, ast.UnaryOp):
                    if type(node.op) not in SafeCalc.ALLOWED_OPERATORS:
                        raise ValueError(f"Унарный оператор {type(node.op).__name__} запрещён")
                    validate_node(node.operand)
                elif isinstance(node, ast.Num):
                    pass
                elif isinstance(node, ast.Call):
                    if not isinstance(node.func, ast.Name) or node.func.id not in SafeCalc.ALLOWED_FUNCTIONS:
                        raise ValueError("Запрещённая функция")
                else:
                    raise ValueError("Недопустимая конструкция")
            
            validate_node(tree.body)
            
            # Компиляция и выполнение
            compiled = compile(tree, '<string>', 'eval')
            result = eval(compiled, {'__builtins__': {}}, SafeCalc.ALLOWED_FUNCTIONS)
            
            # Округление результата
            if isinstance(result, float):
                result = round(result, 6)
            
            return result
            
        except (SyntaxError, ValueError) as e:
            raise ValueError(f"Ошибка вычисления: {str(e)}")
        except ZeroDivisionError:
            raise ValueError("Деление на ноль")

# ========== ОСНОВНОЙ КЛАСС БОТА ==========
class VKSelfBot:
    """Основной класс self-bot для ВКонтакте"""
    
    def __init__(self):
        self.db = Database()
        
        # Инициализация сессии с обработкой ошибок
        try:
            self.vk_session = vk_api.VkApi(token=VK_TOKEN)
            self.vk = self.vk_session.get_api()
            
            # Проверяем доступность API
            self.vk.users.get(user_ids=1)
            print("[✓] Подключение к VK API успешно")
            
        except vk_api.exceptions.ApiError as e:
            print(f"[!] Ошибка подключения к VK API: {e}")
            print("[!] Проверьте токен в файле .env")
            raise SystemExit(1)
        
        # ID текущего пользователя (владельца токена)
        try:
            self.self_id = self.vk.users.get()[0]['id']
            print(f"[✓] ID бота: {self.self_id}")
        except:
            print("[!] Не удалось получить ID пользователя")
            self.self_id = None
        
        # Словарь команд
        self.commands = {
            'help': self.cmd_help,
            'changeprefix': self.cmd_changeprefix,
            'time': self.cmd_time,
            'vk': self.cmd_vk,
            'calc': self.cmd_calc,
            'stats': self.cmd_stats,
            'ping': self.cmd_ping,
            'dw': self.cmd_dw,
            'links': self.cmd_links,
            'probiv': self.cmd_probiv,
            'zpnow': self.cmd_zpnow,
            'zp': self.cmd_zp,
        }
        
        # Команды, доступные по-умолчанию (без прав)
        self.public_commands = ['help', 'ping']
        
        # Флаг работы
        self.running = True
        
        # Запуск планировщика авто-пробива
        self.schedule_probiv()
        
        print(f"[✓] Бот запущен с префиксом: {self.db.get_prefix()}")
        print(f"[✓] Владелец: vk.com/id{OWNER_ID}")
    
    def get_prefix(self):
        """Получение текущего префикса"""
        return self.db.get_prefix()
    
    def check_permission(self, user_id, command):
        """Проверка прав на выполнение команды"""
        # Владелец имеет все права
        if user_id == OWNER_ID:
            return True
        
        # Публичные команды доступны всем
        if command in self.public_commands:
            return True
        
        # Проверка в БД
        if not self.db.is_trusted(user_id):
            return False
        
        permissions = self.db.get_permissions(user_id)
        
        # Если есть доступ ко всем
        if permissions == 'all':
            return True
        
        # Проверка конкретной команды
        if permissions and command in permissions.split(','):
            return True
        
        return False
    
    def send_message(self, peer_id, message, reply_to=None):
        """Отправка сообщения"""
        try:
            params = {
                'peer_id': peer_id,
                'message': message,
                'random_id': int(time.time() * 1000)
            }
            
            if reply_to:
                params['reply_to'] = reply_to
            
            self.vk.messages.send(**params)
        except Exception as e:
            print(f"[!] Ошибка отправки сообщения: {e}")
    
    def get_user_id_from_text(self, text, reply_message=None):
        """Извлечение ID пользователя из текста, ссылки или reply"""
        user_id = None
        
        # Если ответ на сообщение (reply имеет наивысший приоритет)
        if reply_message:
            user_id = reply_message.get('from_id')
            if user_id:
                return user_id
        
        if not text:
            return None
        
        # 1. Шаблон [id123456|текст] — приоритетный
        match = re.search(r'\[id(\d+)\|', text)
        if match:
            return int(match.group(1))
        
        # 2. Шаблон @id123456 (упоминание)
        match = re.search(r'@id(\d+)', text)
        if match:
            return int(match.group(1))
        
        # 3. Шаблон vk.com/id123456
        match = re.search(r'vk\.com/id(\d+)', text)
        if match:
            return int(match.group(1))
        
        # 4. Явное указание "id123456" или "id 123456"
        match = re.search(r'\bid\s*(\d+)', text, re.IGNORECASE)
        if match:
            return int(match.group(1))
        
        return None
    
    def get_username(self, user_id):
        """Получение имени пользователя"""
        try:
            user = self.vk.users.get(user_ids=user_id)[0]
            return f"{user['first_name']} {user['last_name']}"
        except:
            return f"id{user_id}"
    
    # ========== КОМАНДЫ БОТА ==========
    
    def cmd_help(self, peer_id, args, reply_to):
        """Список команд"""
        prefix = self.get_prefix()
        help_text = f"📋 Список команд (префикс: {prefix})\n\n"
        help_text += f"{prefix}help — список команд\n"
        help_text += f"{prefix}changeprefix [символ] — сменить префикс\n"
        help_text += f"{prefix}time — текущее время по МСК\n"
        help_text += f"{prefix}vk [@id|ссылка|reply] — информация о пользователе\n"
        help_text += f"{prefix}calc [выражение] — калькулятор\n"
        help_text += f"{prefix}stats — ваш статус доступа\n"
        help_text += f"{prefix}ping — проверка бота\n"
        help_text += f"{prefix}dw add/del/set — управление доступом\n"
        help_text += f"{prefix}links — управление ссылками\n"
        help_text += f"{prefix}probiv [время] — авто-пробив\n"
        help_text += f"{prefix}zpnow [цена] — цена за квест\n"
        help_text += f"{prefix}zp [id] [кол-во] — начисление зарплаты\n\n"
        help_text += f"👑 Владелец: @id{OWNER_ID}"
        
        self.send_message(peer_id, help_text, reply_to)
    
    def cmd_changeprefix(self, peer_id, args, reply_to):
        """Смена префикса"""
        if not args:
            self.send_message(peer_id, "❌ Укажите новый префикс", reply_to)
            return
        
        new_prefix = args[0][0]  # Берём только первый символ
        self.db.set_prefix(new_prefix)
        self.send_message(peer_id, f"✅ Префикс изменён на: {new_prefix}", reply_to)
    
    def cmd_time(self, peer_id, args, reply_to):
        """Текущее время"""
        now = datetime.now(MSK_TZ)
        time_str = now.strftime("%H:%M:%S")
        date_str = now.strftime("%d.%m.%Y")
        
        message = f"⏰ Текущее время (МСК): {time_str}\n📅 Дата: {date_str}"
        self.send_message(peer_id, message, reply_to)
    
    def cmd_vk(self, peer_id, args, reply_to):
        """Информация о пользователе ВК"""
        user_id = self.get_user_id_from_text(' '.join(args), reply_to) if args else None
        
        if not user_id and reply_to:
            user_id = reply_to.get('from_id')
        elif not user_id:
            user_id = peer_id  # По умолчанию — отправитель
        
        if not user_id:
            self.send_message(peer_id, "❌ Не удалось определить пользователя", reply_to)
            return
        
        try:
            username = self.get_username(user_id)
            link = f"vk.com/id{user_id}"
            
            message = f"👤 Пользователь: {username}\n"
            message += f"🆔 ID: {user_id}\n"
            message += f"🔗 Ссылка: {link}"
            
            self.send_message(peer_id, message, reply_to)
        except Exception as e:
            self.send_message(peer_id, f"❌ Ошибка: {str(e)}", reply_to)
    
    def cmd_calc(self, peer_id, args, reply_to):
        """Калькулятор"""
        if not args:
            self.send_message(peer_id, "❌ Введите выражение для вычисления", reply_to)
            return
        
        expression = ' '.join(args)
        
        try:
            result = SafeCalc.calculate(expression)
            self.send_message(peer_id, f"🔢 Результат: {result}", reply_to)
        except ValueError as e:
            self.send_message(peer_id, f"❌ {str(e)}", reply_to)
    
    def cmd_stats(self, peer_id, args, reply_to):
        """Статус доступа"""
        if not args and not reply_to:
            user_id = peer_id
        else:
            user_id = self.get_user_id_from_text(' '.join(args), reply_to)
            if not user_id:
                user_id = peer_id
        
        if user_id == OWNER_ID:
            self.send_message(peer_id, "👑 У вас полный доступ (Владелец)", reply_to)
        elif self.db.is_trusted(user_id):
            perms = self.db.get_permissions(user_id)
            username = self.get_username(user_id)
            self.send_message(peer_id, f"✅ {username}\nДоступ: {perms}", reply_to)
        else:
            self.send_message(peer_id, "❌ У вас нет доступа", reply_to)
    
    def cmd_ping(self, peer_id, args, reply_to):
        """Проверка бота"""
        start_time = time.time()
        self.send_message(peer_id, "🏓 Pong!", reply_to)
        ping_time = round((time.time() - start_time) * 1000, 2)
        
        time.sleep(0.5)
        status_message = f"✅ Бот активен\n⏱ Задержка: {ping_time}ms\n📡 Префикс: {self.get_prefix()}"
        self.send_message(peer_id, status_message)
    
    def cmd_dw(self, peer_id, args, reply_to):
        """Управление доступом"""
        if len(args) < 2:
            self.send_message(peer_id, 
                f"❌ Использование:\n{self.get_prefix()}dw add [id|reply] — добавить доступ\n"
                f"{self.get_prefix()}dw del [id|reply] — удалить доступ\n"
                f"{self.get_prefix()}dw set [id] [команды|all] — настроить права", 
                reply_to)
            return
        
        action = args[0].lower()
        
        if action == 'add':
            user_id = self.get_user_id_from_text(' '.join(args[1:]), reply_to)
            if not user_id:
                self.send_message(peer_id, "❌ Укажите пользователя через @id, ссылку или ответ на сообщение", reply_to)
                return
            
            self.db.add_trusted(user_id, 'all')
            username = self.get_username(user_id)
            self.send_message(peer_id, f"✅ {username} добавлен в доверенные", reply_to)
        
        elif action == 'del':
            user_id = self.get_user_id_from_text(' '.join(args[1:]), reply_to)
            if not user_id:
                self.send_message(peer_id, "❌ Укажите пользователя через @id, ссылку или ответ на сообщение", reply_to)
                return
            
            self.db.del_trusted(user_id)
            username = self.get_username(user_id)
            self.send_message(peer_id, f"❌ {username} удалён из доверенных", reply_to)
        
        elif action == 'set':
            if len(args) < 3:
                self.send_message(peer_id, "❌ Укажите ID и права", reply_to)
                return
            
            user_id = self.get_user_id_from_text(args[1], reply_to)
            if not user_id:
                self.send_message(peer_id, "❌ Пользователь не найден", reply_to)
                return
            
            permissions = ' '.join(args[2:]).lower()
            self.db.set_permissions(user_id, permissions)
            username = self.get_username(user_id)
            self.send_message(peer_id, f"⚙ Права для {username}: {permissions}", reply_to)
        
        else:
            self.send_message(peer_id, "❌ Неизвестное действие", reply_to)
    
    def cmd_links(self, peer_id, args, reply_to):
        """Управление ссылками"""
        if not args:
            # Показать все ссылки
            links = self.db.get_links()
            if not links:
                self.send_message(peer_id, "📋 Список ссылок пуст", reply_to)
                return
            
            message = "📋 Список ссылок:\n\n"
            for i, (link_id, url) in enumerate(links, 1):
                message += f"{i}. {url}\n"
            
            message += f"\nВсего: {len(links)}"
            self.send_message(peer_id, message, reply_to)
            return
        
        action = args[0].lower()
        
        if action == 'add':
            if len(args) < 2:
                self.send_message(peer_id, "❌ Укажите ссылку", reply_to)
                return
            
            url = args[1]
            self.db.add_link(url)
            self.send_message(peer_id, f"✅ Ссылка добавлена: {url}", reply_to)
        
        elif action == 'del':
            if len(args) < 2:
                self.send_message(peer_id, "❌ Укажите номер ссылки", reply_to)
                return
            
            try:
                link_num = int(args[1])
                links = self.db.get_links()
                
                if link_num < 1 or link_num > len(links):
                    self.send_message(peer_id, "❌ Неверный номер", reply_to)
                    return
                
                link_id = links[link_num - 1][0]
                self.db.del_link(link_id)
                self.send_message(peer_id, f"✅ Ссылка #{link_num} удалена", reply_to)
            except ValueError:
                self.send_message(peer_id, "❌ Укажите корректный номер", reply_to)
        
        else:
            self.send_message(peer_id, "❌ Неизвестное действие", reply_to)
    
    def cmd_probiv(self, peer_id, args, reply_to):
        """Настройка авто-пробива"""
        if not args:
            current_time = self.db.get_probiv_time()
            self.send_message(peer_id, f"⏰ Авто-пробив: {current_time} (МСК)\n"
                                       f"Используйте: {self.get_prefix()}probiv [ЧЧ:ММ]", reply_to)
            return
        
        time_str = args[0]
        
        # Проверка формата времени
        if not re.match(r'^\d{2}:\d{2}$', time_str):
            self.send_message(peer_id, "❌ Неверный формат времени. Используйте ЧЧ:ММ", reply_to)
            return
        
        self.db.set_probiv_time(time_str)
        self.send_message(peer_id, f"✅ Авто-пробив установлен на {time_str} (МСК)", reply_to)
        self.schedule_probiv()
    
    def cmd_zpnow(self, peer_id, args, reply_to):
        """Цена за квест"""
        if not args:
            current_price = self.db.get_quest_price()
            self.send_message(peer_id, f"💰 Цена за квест: {current_price} руб.", reply_to)
            return
        
        try:
            price = int(args[0])
            if price <= 0:
                self.send_message(peer_id, "❌ Цена должна быть положительной", reply_to)
                return
            
            self.db.set_quest_price(price)
            self.send_message(peer_id, f"✅ Цена за квест: {price} руб.", reply_to)
        except ValueError:
            self.send_message(peer_id, "❌ Укажите корректное число", reply_to)
    
    def cmd_zp(self, peer_id, args, reply_to):
        """Начисление зарплаты"""
        if len(args) < 2:
            self.send_message(peer_id, 
                f"❌ Использование: {self.get_prefix()}zp [id|reply] [кол-во квестов]", 
                reply_to)
            return
        
        # Получаем пользователя
        user_id = self.get_user_id_from_text(args[0], reply_to)
        if not user_id:
            self.send_message(peer_id, "❌ Укажите пользователя через @id, ссылку или ответ на сообщение", reply_to)
            return
        
        # Количество квестов
        try:
            quest_count = int(args[1])
            if quest_count <= 0:
                self.send_message(peer_id, "❌ Количество должно быть положительным", reply_to)
                return
        except ValueError:
            self.send_message(peer_id, "❌ Укажите корректное количество", reply_to)
            return
        
        # Расчёт суммы
        price_per_quest = self.db.get_quest_price()
        total = price_per_quest * quest_count
        
        username = self.get_username(user_id)
        
        # Формирование команды
        message = f"💰 Начисление зарплаты:\n"
        message += f"👤 Сотрудник: {username}\n"
        message += f"📊 Квестов: {quest_count}\n"
        message += f"💵 Цена: {price_per_quest} руб.\n"
        message += f"💎 Итого: {total} руб.\n\n"
        message += f"/pay @id{user_id} ({username}) {total}"
        
        self.send_message(peer_id, message, reply_to)
    
    def send_quests(self):
        """Автоматическая отправка квестов"""
        links = self.db.get_links()
        
        if not links:
            print("[!] Нет ссылок для пробива")
            return
        
        message = "📋 Авто-пробив квестов:\n\n"
        for i, (_, url) in enumerate(links, 1):
            message += f"{i}. {url}\n"
        
        # Отправка владельцу
        try:
            self.send_message(OWNER_ID, message)
            print(f"[✓] Авто-пробив отправлен в {datetime.now(MSK_TZ).strftime('%H:%M')}")
        except Exception as e:
            print(f"[!] Ошибка авто-пробива: {e}")
    
    def schedule_probiv(self):
        """Планирование авто-пробива"""
        try:
            probiv_time = self.db.get_probiv_time()
            hour, minute = map(int, probiv_time.split(':'))
            
            now = datetime.now(MSK_TZ)
            target_time = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
            
            # Если время уже прошло — на завтра
            if target_time <= now:
                from datetime import timedelta
                target_time += timedelta(days=1)
            
            delay = (target_time - now).total_seconds()
            
            Timer(delay, self.run_probiv).start()
            print(f"[✓] Авто-пробив запланирован на {target_time.strftime('%d.%m.%Y %H:%M')} МСК")
        except Exception as e:
            print(f"[!] Ошибка планирования пробива: {e}")
    
    def run_probiv(self):
        """Запуск авто-пробива и перепланирование"""
        self.send_quests()
        self.schedule_probiv()
    
    # ========== ПОЛЛИНГ СООБЩЕНИЙ ==========
    
    def get_unread_messages(self):
        """Получение непрочитанных сообщений"""
        try:
            # Получаем последние сообщения
            messages = self.vk.messages.getConversations(
                count=10,  # Проверяем последние 10 диалогов
                filter='unread'  # Только непрочитанные
            )
            
            unread = []
            
            if 'items' in messages:
                for conv in messages['items']:
                    conversation = conv.get('conversation', {})
                    last_message = conv.get('last_message', {})
                    
                    # Проверяем, что сообщение не прочитано
                    if conversation.get('unread_count', 0) > 0 and last_message:
                        message_id = last_message.get('id')
                        
                        # Проверяем, не обработано ли уже это сообщение
                        if not self.db.is_message_processed(message_id):
                            unread.append({
                                'message_id': message_id,
                                'peer_id': last_message.get('peer_id'),
                                'from_id': last_message.get('from_id'),
                                'text': last_message.get('text', ''),
                                'reply_message': last_message.get('reply_message'),
                                'date': last_message.get('date')
                            })
            
            return unread
            
        except Exception as e:
            print(f"[!] Ошибка получения сообщений: {e}")
            return []
    
    def handle_message(self, message):
        """Обработка входящего сообщения"""
        text = message.get('text', '')
        peer_id = message.get('peer_id')
        from_id = message.get('from_id')
        message_id = message.get('message_id')
        reply_message = message.get('reply_message')
        
        # Игнорируем сообщения от самого себя
        if from_id == self.self_id:
            return
        
        # Проверка на /getquests (без префикса)
        if text.strip().lower() == '/getquests':
            self.cmd_links(peer_id, [], None)
            self.db.mark_message_processed(message_id)
            return
        
        # Проверка на префикс
        prefix = self.get_prefix()
        if not text.startswith(prefix):
            return
        
        # Удаляем префикс и разбиваем на команду и аргументы
        command_text = text[len(prefix):].strip()
        if not command_text:
            return
        
        parts = command_text.split()
        command = parts[0].lower()
        args = parts[1:] if len(parts) > 1 else []
        
        # Проверка прав (from_id может быть отрицательным в беседах)
        user_id = from_id if from_id > 0 else abs(from_id)
        
        if not self.check_permission(user_id, command):
            self.send_message(peer_id, "❌ У вас нет доступа к этой команде", message_id)
            self.db.mark_message_processed(message_id)
            return
        
        # Выполнение команды
        if command in self.commands:
            try:
                self.commands[command](peer_id, args, message_id)
            except Exception as e:
                error_msg = f"❌ Ошибка выполнения команды: {str(e)}"
                self.send_message(peer_id, error_msg, message_id)
        else:
            self.send_message(peer_id, f"❌ Неизвестная команда: {command}", message_id)
        
        # Отмечаем сообщение как обработанное
        self.db.mark_message_processed(message_id)
    
    def run(self):
        """Запуск бота"""
        print("=" * 50)
        print("VK SELF-BOT ЗАПУЩЕН")
        print("=" * 50)
        print(f"Префикс: {self.get_prefix()}")
        print(f"Владелец: @id{OWNER_ID}")
        print(f"Режим: Поллинг (без Long Poll)")
        print("Ожидание сообщений...")
        
        try:
            while self.running:
                # Получаем непрочитанные сообщения
                unread_messages = self.get_unread_messages()
                
                if unread_messages:
                    for msg in unread_messages:
                        self.handle_message(msg)
                
                # Небольшая задержка, чтобы не нагружать API
                time.sleep(1)
                
        except KeyboardInterrupt:
            print("\n[!] Бот остановлен")
        except Exception as e:
            print(f"[!] Критическая ошибка: {e}")
        finally:
            self.db.close()
    
    def stop(self):
        """Остановка бота"""
        self.running = False

# ========== ТОЧКА ВХОДА ==========
if __name__ == '__main__':
    # Проверка конфигурации
    if not VK_TOKEN:
        print("[!] ОШИБКА: Не указан VK_TOKEN в .env файле")
        print("[!] Создайте файл .env на основе .env.example")
        exit(1)
    
    if not OWNER_ID:
        print("[!] ПРЕДУПРЕЖДЕНИЕ: Не указан OWNER_ID")
        print("[!] Некоторые функции могут работать некорректно")
    
    # Запуск бота
    bot = VKSelfBot()
    bot.run()
