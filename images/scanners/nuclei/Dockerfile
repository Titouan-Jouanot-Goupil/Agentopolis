# Nuclei: its templates against the tester's throwaway copy, weekly. The copy
# has no internet, so the templates are baked in here, fresh at every rebuild.
# Pin bumped by hand after the 7-day cool-down.
ARG NUCLEI_VERSION=3.11.1
FROM projectdiscovery/nuclei:v${NUCLEI_VERSION}
RUN apk upgrade --no-cache \
 && nuclei -update-templates -ud /opt/nuclei-templates \
 && chmod -R a+rX /opt/nuclei-templates \
 && rm -rf /root/.config /root/.cache
ENV HOME=/tmp
USER 10001:0
ENTRYPOINT ["nuclei"]
