import React, { useEffect, useRef, useState } from "react";
import L from "leaflet";
import "leaflet/dist/leaflet.css";

const DEFAULT_HOSPITAL = { lat: 12.9716, lng: 77.5946 };
const PREVIEW_HOME = {
  patient_id: "preview",
  home_lat: 12.9485,
  home_lng: 77.5712,
  fallback_travel_mins: 18,
  fallback_distance_km: 4.5,
};

const TRAFFIC_FACTORS = [
  { id: "light", mult: 1.0, key: "map.trafficLight" },
  { id: "moderate", mult: 1.25, key: "map.trafficModerate" },
  { id: "heavy", mult: 1.6, key: "map.trafficHeavy" },
];

const MEMORY_ROUTE_CACHE = new Map();

function buildBaseRoute(baseMins, distanceKm, coords, source) {
  return {
    baseMins: Math.max(5, Math.round(baseMins)),
    distanceKm: Number(Number(distanceKm || 4.5).toFixed(1)),
    coords,
    source,
  };
}

function applyTrafficToRoute(baseRoute, trafficId = "moderate") {
  const entry = TRAFFIC_FACTORS.find((f) => f.id === trafficId) || TRAFFIC_FACTORS[1];
  const minMins = Math.max(5, Math.round(baseRoute.baseMins * entry.mult));
  const maxMins =
    trafficId === "light"
      ? Math.max(minMins + 3, Math.round(baseRoute.baseMins * 1.15))
      : trafficId === "heavy"
        ? Math.max(minMins + 6, Math.round(baseRoute.baseMins * 1.85))
        : Math.max(minMins + 4, Math.round(baseRoute.baseMins * 1.45));
  return {
    ...baseRoute,
    traffic: entry.id,
    minMins,
    maxMins,
    travelRange: `${minMins}-${maxMins} mins`,
  };
}

function readCachedRoute(cacheKey) {
  if (MEMORY_ROUTE_CACHE.has(cacheKey)) {
    return { ...MEMORY_ROUTE_CACHE.get(cacheKey), source: "cached" };
  }
  try {
    const raw = window.localStorage.getItem(`saathi_route_${cacheKey}`);
    if (raw) {
      const parsed = JSON.parse(raw);
      MEMORY_ROUTE_CACHE.set(cacheKey, parsed);
      return { ...parsed, source: "cached" };
    }
  } catch {
    // Ignore storage read errors
  }
  return null;
}

function writeCachedRoute(cacheKey, routeObj) {
  MEMORY_ROUTE_CACHE.set(cacheKey, routeObj);
  try {
    window.localStorage.setItem(`saathi_route_${cacheKey}`, JSON.stringify(routeObj));
  } catch {
    // Ignore storage write errors
  }
}

export default function TravelMap({
  patient,
  trafficMode = "moderate",
  onTrafficChange,
  onRouteChange,
  t,
}) {
  const mapElRef = useRef(null);
  const mapObjRef = useRef(null);
  const layerGroupRef = useRef(null);
  const onRouteChangeRef = useRef(onRouteChange);
  onRouteChangeRef.current = onRouteChange;

  const hasPatientHome = Boolean(patient?.home_lat && patient?.home_lng);
  const homeLat = hasPatientHome ? Number(patient.home_lat) : PREVIEW_HOME.home_lat;
  const homeLng = hasPatientHome ? Number(patient.home_lng) : PREVIEW_HOME.home_lng;
  const fallbackMins = hasPatientHome
    ? Number(patient.fallback_travel_mins || 18)
    : PREVIEW_HOME.fallback_travel_mins;
  const fallbackKm = hasPatientHome
    ? Number(patient.fallback_distance_km || 4.5)
    : PREVIEW_HOME.fallback_distance_km;
  const hospLat = Number(patient?.hospital?.lat || DEFAULT_HOSPITAL.lat);
  const hospLng = Number(patient?.hospital?.lng || DEFAULT_HOSPITAL.lng);
  const patientKey = patient?.patient_id || "preview";

  const [baseRoute, setBaseRoute] = useState(() =>
    buildBaseRoute(fallbackMins, fallbackKm, [[homeLat, homeLng], [hospLat, hospLng]], "loading")
  );
  const routeState = applyTrafficToRoute(baseRoute, trafficMode);
  const [mapError, setMapError] = useState(false);
  const [tileError, setTileError] = useState(false);

  // Notify parent whenever computed route or selected traffic multiplier changes
  useEffect(() => {
    onRouteChangeRef.current?.(routeState);
  }, [baseRoute, trafficMode]);

  // Fetch OSRM route (or cached per patient) with non-blocking fallback to stored duration
  useEffect(() => {
    let cancelled = false;
    const cacheKey = `${patientKey}_${homeLat}_${homeLng}`;
    const fallbackResult = buildBaseRoute(
      fallbackMins,
      fallbackKm,
      [
        [homeLat, homeLng],
        [hospLat, hospLng],
      ],
      "fallback"
    );

    const cached = readCachedRoute(cacheKey);
    if (cached) {
      const normalized = cached.baseMins
        ? cached
        : buildBaseRoute(cached.minMins || fallbackMins, cached.distanceKm || fallbackKm, cached.coords, "cached");
      setBaseRoute(normalized);
      return undefined;
    }

    // Emit immediate non-blocking fallback estimate while OSRM is queried
    setBaseRoute({ ...fallbackResult, source: "loading" });

    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 4500);
    const url = `https://router.project-osrm.org/route/v1/driving/${homeLng},${homeLat};${hospLng},${hospLat}?overview=full&geometries=geojson`;

    fetch(url, { signal: controller.signal })
      .then((res) => {
        if (!res.ok) throw new Error("OSRM error");
        return res.json();
      })
      .then((data) => {
        if (cancelled) return;
        const route = data?.routes?.[0];
        if (!route || !route.geometry?.coordinates?.length) {
          throw new Error("Empty OSRM route");
        }
        const coords = route.geometry.coordinates.map(([lng, lat]) => [lat, lng]);
        const computed = buildBaseRoute(route.duration / 60, route.distance / 1000, coords, "osrm");
        writeCachedRoute(cacheKey, computed);
        setBaseRoute(computed);
      })
      .catch(() => {
        if (cancelled) return;
        setBaseRoute(fallbackResult);
      })
      .finally(() => clearTimeout(timer));

    return () => {
      cancelled = true;
      clearTimeout(timer);
      controller.abort();
    };
  }, [patientKey, homeLat, homeLng, hospLat, hospLng, fallbackMins, fallbackKm]);

  // Initialize Leaflet map once safely
  useEffect(() => {
    if (!mapElRef.current || mapObjRef.current) return undefined;
    try {
      const map = L.map(mapElRef.current, {
        zoomControl: false,
        attributionControl: false,
      }).setView([hospLat, hospLng], 12);

      const tiles = L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
        maxZoom: 18,
      });
      tiles.on("tileerror", () => setTileError(true));
      tiles.addTo(map);

      layerGroupRef.current = L.layerGroup().addTo(map);
      mapObjRef.current = map;
    } catch {
      setMapError(true);
    }

    return () => {
      if (mapObjRef.current) {
        try {
          mapObjRef.current.remove();
        } catch {
          // Ignore teardown errors
        }
        mapObjRef.current = null;
        layerGroupRef.current = null;
      }
    };
  }, [hospLat, hospLng]);

  // Update markers & polyline whenever routeState or translated labels change
  useEffect(() => {
    const map = mapObjRef.current;
    const group = layerGroupRef.current;
    if (!map || !group || mapError) return;
    try {
      group.clearLayers();
      const lineCoords = routeState.coords?.length
        ? routeState.coords
        : [
            [homeLat, homeLng],
            [hospLat, hospLng],
          ];

      L.polyline(lineCoords, {
        color: trafficMode === "heavy" ? "#C48A2F" : "#5F7F67",
        weight: 4,
        dashArray: routeState.source === "fallback" || routeState.source === "loading" ? "6 6" : undefined,
      }).addTo(group);

      L.circleMarker([homeLat, homeLng], {
        radius: 7,
        color: "#1E2B24",
        fillColor: "#F8F7F1",
        fillOpacity: 1,
        weight: 2,
      })
        .bindTooltip(t("map.patientHome"), { permanent: true, direction: "top", offset: [0, -6] })
        .addTo(group);

      L.circleMarker([hospLat, hospLng], {
        radius: 8,
        color: "#5F7F67",
        fillColor: "#5F7F67",
        fillOpacity: 1,
        weight: 2,
      })
        .bindTooltip(t("map.demoHospital"), { permanent: true, direction: "top", offset: [0, -6] })
        .addTo(group);

      const bounds = L.latLngBounds(lineCoords);
      map.fitBounds(bounds, { padding: [26, 26], maxZoom: 14 });
    } catch {
      setMapError(true);
    }
  }, [baseRoute, trafficMode, homeLat, homeLng, hospLat, hospLng, mapError, t]);

  const sourceLabel =
    routeState.source === "osrm"
      ? t("map.sourceOsrm")
      : routeState.source === "cached"
        ? t("map.sourceCached")
        : routeState.source === "loading"
          ? t("map.sourceLoading")
          : t("map.sourceFallback");

  return (
    <div className="travel-map-box" aria-label={t("map.title")}>
      <div className="travel-map-head">
        <strong>{t("map.title")}</strong>
        <span className="helper" style={{ margin: 0 }}>
          {sourceLabel}
        </span>
      </div>

      <div className="lang-chips" role="group" aria-label={t("map.trafficLabel")}>
        {TRAFFIC_FACTORS.map((item) => (
          <button
            type="button"
            key={item.id}
            className={"chip " + (trafficMode === item.id ? "active" : "")}
            aria-pressed={trafficMode === item.id}
            onClick={() => onTrafficChange?.(item.id)}
          >
            {t(item.key)}
          </button>
        ))}
      </div>

      {!mapError ? (
        <div ref={mapElRef} className="leaflet-mini-frame" />
      ) : (
        <div className="travel-map-fallback">
          <span>{t("map.patientHome")} → {t("map.demoHospital")}</span>
        </div>
      )}

      {(tileError || mapError) && (
        <p className="helper" style={{ marginTop: 6 }}>
          {t("map.unavailableNote")}
        </p>
      )}
      {!hasPatientHome && (
        <p className="helper" style={{ marginTop: 6 }}>
          {t("map.previewNote")}
        </p>
      )}

      <div className="travel-map-metrics">
        <div>
          <label>{t("map.distance")}</label>
          <span>{routeState.distanceKm.toFixed(1)} km</span>
        </div>
        <div>
          <label>{t("map.etaRange")}</label>
          <span>
            {routeState.minMins}–{routeState.maxMins} mins{" "}
            <small className="helper" style={{ display: "inline", margin: 0 }}>
              ({t("map.estimateNote")})
            </small>
          </span>
        </div>
      </div>
    </div>
  );
}
