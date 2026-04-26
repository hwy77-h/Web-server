
项目文件说明
web_server.py：服务器主程序
www/：用于测试的网页资源目录
logs/access.log：服务器生成的访问日志文件

运行方法
  python web_server.py --host 127.0.0.1 --port 9001 --root www --log logs/access.log


测试示例
浏览器访问：
  http://127.0.0.1:9001/
  http://127.0.0.1:9001/sample.txt
  http://127.0.0.1:9001/image.png

owerShell 测试命令
  curl.exe -i http://127.0.0.1:9001/sample.txt
  curl.exe -I http://127.0.0.1:9001/sample.txt
  curl.exe -i http://127.0.0.1:9001/notfound.txt
  curl.exe -i -H "Connection: close" http://127.0.0.1:9001/sample.txt
  curl.exe -i -H "If-Modified-Since: Wed, 24 Apr 2030 10:00:00 GMT" http://127.0.0.1:9001/sample.txt

