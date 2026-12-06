import asyncio
import websockets
import cv2
import numpy as np
import struct
import threading
import time
import os
import queue

WS_URL = "wss://super-auth.onrender.com/ws/operator"

clients = {}  # {cid: websocket}
viewing = {}  # {cid: bool}
active_cid = None
remote_w, remote_h = 1920, 1080
window_w, window_h = 960, 540
is_dragging = False
last_mouse_send = 0
ws_loop = None
frame_queue = queue.Queue()

def send_packet(ws, p_type, payload):
    if not ws: return
    try:
        length = struct.pack('!I', len(payload) + 1)
        packet = length + struct.pack('B', p_type) + payload
        asyncio.run_coroutine_threadsafe(ws.send(packet), ws_loop)
    except Exception:
        pass

def on_mouse(event, x, y, flags, param):
    global last_mouse_send, is_dragging, active_cid
    if active_cid is None or active_cid not in clients: return
    
    if event == cv2.EVENT_LBUTTONDOWN: is_dragging = True
    elif event == cv2.EVENT_LBUTTONUP: is_dragging = False
    
    now = time.time()
    if event == cv2.EVENT_MOUSEMOVE:
        limit = 0.001 if is_dragging else 0.015
        if now - last_mouse_send < limit: return
        last_mouse_send = now
    
    try:
        rect = cv2.getWindowImageRect("Remote Desktop")
        win_w, win_h = rect[2], rect[3]
    except:
        win_w, win_h = window_w, window_h

    img_ratio = remote_w / remote_h
    win_ratio = win_w / win_h

    if win_ratio > img_ratio:
        display_w = int(win_h * img_ratio)
        display_h = win_h
        offset_x = (win_w - display_w) // 2
        offset_y = 0
    else:
        display_w = win_w
        display_h = int(win_w / img_ratio)
        offset_x = 0
        offset_y = (win_h - display_h) // 2

    x -= offset_x
    y -= offset_y

    if x < 0 or y < 0 or x >= display_w or y >= display_h: return

    rx = int(x * (remote_w / display_w))
    ry = int(y * (remote_h / display_h))

    if event == cv2.EVENT_MOUSEMOVE: button, action = 2, 0
    elif event == cv2.EVENT_LBUTTONDOWN: button, action = 0, 1
    elif event == cv2.EVENT_LBUTTONUP: button, action = 0, 0
    elif event == cv2.EVENT_RBUTTONDOWN: button, action = 1, 1
    elif event == cv2.EVENT_RBUTTONUP: button, action = 1, 0
    else: return

    send_packet(clients[active_cid], 0x03, struct.pack('iiii', rx, ry, button, action))

async def on_message(cid, message):
    if len(message) < 5: return
    length = struct.unpack('!I', message[0:4])[0]
    p_type = struct.unpack('B', message[4:5])[0]
    payload = message[5:]

    if p_type == 0x02 and len(payload) > 8:
        if not viewing.get(cid, False): return
        w = struct.unpack('i', payload[0:4])[0]
        h = struct.unpack('i', payload[4:8])[0]
        
        if active_cid == cid:
            frame_queue.put((cid, w, h, payload[8:]))

async def ws_client():
    global ws_loop
    ws_loop = asyncio.get_running_loop()
    while True:
        try:
            async with websockets.connect(WS_URL) as ws:
                print("[+] Connected to Render Server")
                cid = id(ws)
                clients[cid] = ws
                viewing[cid] = False
                
                async for message in ws:
                    await on_message(cid, message)
                    
        except Exception as e:
            print(f"[-] Connection lost: {e}")
            await asyncio.sleep(3)

def gui_loop():
    global remote_w, remote_h, active_cid
    window_created = False
    
    while True:
        try:
            if active_cid is None:
                time.sleep(0.1)
                continue
                
            cid, w, h, raw_data = frame_queue.get(timeout=0.1)
            remote_w, remote_h = w, h
            
            img = np.frombuffer(raw_data, dtype=np.uint8)
            img = img.reshape((h, w, 4))
            img_bgr = cv2.cvtColor(img, cv2.COLOR_BGRA2BGR)
            
            if not window_created:
                cv2.namedWindow("Remote Desktop", cv2.WINDOW_NORMAL)
                cv2.resizeWindow("Remote Desktop", window_w, window_h)
                cv2.setMouseCallback("Remote Desktop", on_mouse)
                window_created = True
            
            cv2.imshow("Remote Desktop", img_bgr)
            
            key = cv2.waitKey(1)
            
            if key == ord('q') or cv2.getWindowProperty("Remote Desktop", cv2.WND_PROP_VISIBLE) < 1:
                viewing[cid] = False
                send_packet(clients[cid], 0x07, b'')
                cv2.destroyWindow("Remote Desktop")
                window_created = False
                active_cid = None
                continue
                
            if key != -1:
                send_packet(clients[cid], 0x04, struct.pack('i?', key, True))
                send_packet(clients[cid], 0x04, struct.pack('i?', key, False))
                
        except queue.Empty:
            pass
        except Exception as e:
            print(f"[-] GUI error: {e}")
            time.sleep(0.1)

def cli_menu():
    global active_cid
    while True:
        print("\n--- MENU ---")
        print("1. List connected PCs")
        print("2. Select PC to control")
        print("3. Stop viewing specific PC")
        print("4. Terminate specific PC (Kill)")
        print("5. Exit Server")
        choice = input("> ")

        if choice == '1':
            if not clients: print("No PCs connected.")
            for cid in clients:
                status = "Viewing" if viewing.get(cid) else "Idle"
                print(f"ID: {cid} | Status: {status}")
        elif choice == '2':
            try:
                cid = int(input("Enter ID to control: "))
                if cid in clients:
                    active_cid = cid
                    viewing[cid] = True
                    send_packet(clients[cid], 0x06, b'')
                    print(f"[*] Switched to PC ID {cid}.")
                else:
                    print("Invalid ID.")
            except ValueError:
                print("Please enter a number.")
        elif choice == '3':
            try:
                cid = int(input("Enter ID to stop viewing: "))
                if cid in clients:
                    viewing[cid] = False
                    send_packet(clients[cid], 0x07, b'')
                    
                    if active_cid == cid:
                        active_cid = None
                        
                    print(f"[*] Stop request sent for PC ID {cid}.")
                else:
                    print("Invalid ID.")
            except ValueError:
                print("Please enter a number.")
        elif choice == '4':
            try:
                cid = int(input("Enter ID to terminate: "))
                if cid in clients:
                    viewing[cid] = False
                    send_packet(clients[cid], 0x05, b'')
                    
                    if active_cid == cid:
                        active_cid = None
                        
                    print(f"[*] Terminate signal sent to PC ID {cid}.")
                else:
                    print("Invalid ID.")
            except ValueError:
                print("Please enter a number.")
        elif choice == '5':
            print("[*] Exiting server...")
            os._exit(0)

async def main():
    threading.Thread(target=gui_loop, daemon=True).start()
    threading.Thread(target=cli_menu, daemon=True).start()
    await ws_client()

if __name__ == "__main__":
    asyncio.run(main())
