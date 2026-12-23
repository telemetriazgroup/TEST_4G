cd /home/ztrack/mongo/Proyectos/TCP_UNIFICADO/TEST_4G
docker compose --profile 9915 up -d --build backend_9915 serial_9915
docker compose --profile 9914 up -d --build backend_9914 serial_9914

docker compose --profile 9915 up -d --build backend_9915 serial_9915

en el puerto serial 9915 , tenemos equipos que se conectan de la siguiente manera 

Tenemos equipos  que tienen esta MAC que su usarma como imei en nuestro equipo >
D4AD20E010D8   

D4
AD
20
E0
10
D8
 y llega d eesta forma , hay 0 que estan demas que deben ser limpiados y por ultimo no llega el ultimo digito de la MAC
d40ad0200e00100d

d4
0ad
020
0e0
010
0d

Asi en AMbos 

D4AD20E00F4C  ZGRU8236464


D4
AD
20
E0
0F
4C

d4
0ad
020
0e0
00f
04


entonces se requiere que le programa reconozca estos equipos que empiezan con d4 , ya no lo transforme para que valide el imei sino que reconzca como una nueva forma de equipo conectado por red y sepa en el caso de d40ad0200e00100d , lo limpiea

d4
0ad
020
0e0
00f
04

pasa a  :

d4
ad
20
e0
0f
4

entonces el imie para etse equipo es d4ad20e00f4 , y empieza a asimilarlo como equipo y le consulta d eforma periodica . de tal form aque tengamos los datos d elos equipos . 



