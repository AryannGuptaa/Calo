import re

path = r'c:\Users\aryan gupta\OneDrive\Desktop\Calo\plivo-ivr\main.py'
with open(path, 'r', encoding='utf-8') as f:
    content = f.read()

content = content.replace(' finishOnKey="#"', '')
content = content.replace('timeout="10"', 'timeout="15"')
content = content.replace('timeout="8"', 'timeout="15"')
content = content.replace('retries="1"', 'retries="2"')
content = content.replace('followed by the hash key', '')

with open(path, 'w', encoding='utf-8') as f:
    f.write(content)

print('Done')
