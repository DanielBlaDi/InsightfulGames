cd $REPO
python3 $S/t/escala.py $S/ev/escala.json auth_profile
for g in mongodb mysql postgres_corta postgres_larga mongo_analysis multiplayer gamelogic singleplayer analisis rabbit vencimientos autorestart senales reinicio secretos; do python3 $S/t/fase1.py $S/ev/resultados.json $g > $S/ev/$g.log 2>&1; grep -E 'FALLO|TOTAL' $S/ev/$g.log | cut -c1-330; done
