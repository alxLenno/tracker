FROM eclipse-mosquitto:2
COPY start.sh /tracker/start.sh
COPY mosquitto.conf /tracker/mosquitto.conf
RUN chmod 755 /tracker/start.sh
EXPOSE 8883
ENTRYPOINT ["/tracker/start.sh"]
