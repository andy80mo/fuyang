# -*- coding: utf-8 -*-
"""临时工具:拉 C2 status 并打印关键字段(utf-8 安全)。"""
import json
import os
import urllib.request

C2 = 'https://andy80mo.x10.network/fy/beat.php'

def main():
    d = json.load(urllib.request.urlopen(C2 + '?action=status', timeout=20))
    print('beats', d.get('beats'))
    print('exec_recent', json.dumps(d.get('executions_recent', [])[-3:], ensure_ascii=False)[:600])
    for v in d.get('visitors', []):
        print('visitor', v.get('vid'), str(v.get('device_info', ''))[:50], 'wake', v.get('wake_total'))
    print('photos', json.dumps(d.get('photos', [])[-5:], ensure_ascii=False))

if __name__ == '__main__':
    main()