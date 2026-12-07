# The city's database: the official PostgreSQL 18 image, built locally so the
# security service can rebuild it on a fresh base, test it on a throwaway stack
# and roll back to city-db:previous, like every other city image.
FROM postgres:18
# The Debian packages get their security fixes at every rebuild, without
# waiting for the next official image.
RUN apt-get update && apt-get upgrade -y && rm -rf /var/lib/apt/lists/*
