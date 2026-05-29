-- 创建数据库用户示例，请根据本地环境修改用户名和密码

CREATE USER 'your_mysql_user'@'%' IDENTIFIED BY 'your_mysql_password';

GRANT ALL PRIVILEGES ON aiwear.* TO 'your_mysql_user'@'%';

FLUSH PRIVILEGES;
