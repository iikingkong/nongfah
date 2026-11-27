# mphone: สั่งงานมือถือหลายเครื่องด้วยคำสั่งเดียว

เครื่องมือบรรทัดคำสั่ง (Python ไฟล์เดียว ไม่ต้องติดตั้งไลบรารีเพิ่ม) สำหรับสั่งงานมือถือ Android
หลายเครื่องพร้อมกันผ่าน ADB เหมาะกับงานทดสอบแอปบนหลายรุ่น ห้องแล็บอุปกรณ์ หรือการตั้งค่าเครื่องในองค์กร

## เตรียมเครื่อง

1. ติดตั้ง [Android Platform Tools](https://developer.android.com/tools/releases/platform-tools) (มี `adb`) และ Python 3.9 ขึ้นไป
2. ที่มือถือแต่ละเครื่อง: ตั้งค่า → เกี่ยวกับโทรศัพท์ → แตะ "หมายเลขบิลด์" 7 ครั้ง → ตัวเลือกสำหรับนักพัฒนา → เปิด **USB debugging**
3. ต่อสาย USB (ใช้ USB hub แบบมีไฟเลี้ยงถ้ามีหลายเครื่อง) แล้วกด "อนุญาต" ที่หน้าจอมือถือ
4. ตรวจสอบด้วย `python3 mphone.py devices`

> ต่อแบบไร้สายได้: `adb pair IP:PORT` (Android 11 ขึ้นไป) หรือ `adb tcpip 5555` แล้วตามด้วย `adb connect IP:5555`

## การใช้งาน

```bash
python3 mphone.py devices                         # ดูรายการเครื่อง
python3 mphone.py info                            # รุ่น / Android / แบต / พื้นที่ว่าง
python3 mphone.py shell "settings put system screen_off_timeout 600000"
python3 mphone.py install app-debug.apk --grant   # ติดตั้งแอปทุกเครื่อง
python3 mphone.py launch com.example.myapp        # เปิดแอป
python3 mphone.py screenshot --out shots/         # จับภาพทุกเครื่อง
python3 mphone.py tap 540 1200                    # แตะหน้าจอ
python3 mphone.py swipe 500 1500 500 400 300      # ปัดขึ้น
python3 mphone.py text "hello world"              # พิมพ์ข้อความ
python3 mphone.py key home                        # home/back/power/enter/wakeup/...
python3 mphone.py push config.json /sdcard/       # ส่งไฟล์
python3 mphone.py pull /sdcard/Download --out out # ดึงไฟล์ (แยกโฟลเดอร์ตามเครื่อง)
python3 mphone.py reboot
```

### เลือกเฉพาะบางเครื่อง

```bash
python3 mphone.py -s R58N123ABC,192.168.1.20:5555 info

python3 mphone.py groups set lab1 R58N123ABC,R58N456DEF   # สร้างกลุ่ม
python3 mphone.py -g lab1 reboot
python3 mphone.py groups list
```

### รันชุดคำสั่งจากไฟล์

ดูตัวอย่างได้ใน `example_script.txt`:

```bash
python3 mphone.py script example_script.txt --stop-on-error
```

### ตัวเลือกทั่วไป

| ตัวเลือก | ความหมาย |
|---|---|
| `-s` | ระบุ serial ของเครื่อง คั่นด้วยจุลภาค |
| `-g` | ใช้กลุ่มเครื่องจาก `groups.json` |
| `-w` | จำนวนเครื่องที่สั่งพร้อมกัน (ค่าเริ่มต้น 16) |
| `-t` | เวลารอต่อเครื่อง เป็นวินาที (ค่าเริ่มต้น 60) |

ตัวแปรแวดล้อม: `ADB` (ตำแหน่งไฟล์ adb), `MPHONE_GROUPS` (ตำแหน่งไฟล์กลุ่ม), `NO_COLOR`

## ข้อควรรู้

- พิกัด `tap`/`swipe` ขึ้นกับความละเอียดจอ ถ้าเครื่องต่างรุ่นกันควรแยกเป็นกลุ่มตามรุ่น
- `text` พิมพ์ได้เฉพาะตัวอักษร ASCII (ข้อจำกัดของ `adb input`) ถ้าต้องพิมพ์ภาษาไทยให้ใช้ IME อย่าง ADBKeyboard
- ใช้กับเครื่องที่คุณเป็นเจ้าของหรือได้รับอนุญาตเท่านั้น และไม่ควรใช้ปั๊มยอดวิว ยอดไลก์ หรือสร้างบัญชีปลอม
  เพราะผิดข้อตกลงของแพลตฟอร์มส่วนใหญ่
