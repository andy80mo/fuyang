# -*- coding: utf-8 -*-
"""beat.php ack 改为 GET/POST 双通道(PC 引擎用 POST 回执)。"""

P = r'D:\jcode\牧羊\web-demo\fy\beat.php'

OLD = """if ($action === 'ack') {
    $id     = isset($_GET['id'])     ? mb_substr($_GET['id'], 0, 40)   : '';
    $device = isset($_GET['device']) ? mb_substr($_GET['device'], 0, 60) : 'unknown';
    $ok     = (isset($_GET['ok']) && $_GET['ok'] === '1');
    $note   = isset($_GET['note'])   ? mb_substr($_GET['note'], 0, 300) : '';"""

NEW = """if ($action === 'ack') {
    $acksrc = array_merge($_GET, $_POST);  /* GET/POST 双通道:PC 引擎走 POST 回执 */
    $id     = isset($acksrc['id'])     ? mb_substr($acksrc['id'], 0, 40)   : '';
    $device = isset($acksrc['device']) ? mb_substr($acksrc['device'], 0, 60) : 'unknown';
    $ok     = (isset($acksrc['ok']) && $acksrc['ok'] === '1');
    $note   = isset($acksrc['note'])   ? mb_substr($acksrc['note'], 0, 300) : '';"""


def main():
    raw = open(P, encoding='utf-8').read()
    if 'acksrc' in raw:
        print('already patched')
        return
    crlf = '\r\n' in raw
    s = raw.replace('\r\n', '\n')
    assert OLD in s, 'ack block not found'
    s = s.replace(OLD, NEW, 1)
    if crlf:
        s = s.replace('\n', '\r\n')
    with open(P, 'w', encoding='utf-8', newline='') as f:
        f.write(s)
    print('beat.php patched')


if __name__ == '__main__':
    main()