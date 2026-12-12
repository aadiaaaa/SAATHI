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

const MEMORY_ROUTE_CACHE = new Map();

function buildRouteResult(minMins, distanceKm, coords, source) {
  const safeMin = Math.max(5, Math.round(minMins));
  const safeMax = Math.max(safeMin + 5, Math.round(safeMin * 1.6));
  return {
    minMins: safeMin,
    maxMins: safeMax,
    travelRange: `${safeMin}-${safeMax} mins`,
    distanceKm: Number(Number(distanceKm || 4.5).toFixed(1)),
    coords,
    source,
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

export default function TravelMap({ patient, onRouteChange, t }) {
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

  const [routeState, setRouteState] = useState(() =>
    buildRouteResult(fallbackMins, fallbackKm, [[homeLat, homeLng], [hospLat, hospLng]], "loading")
  );
  const [mapError, setMapError] = useState(false);
  const [tileError, setTileError] = useState(false);

  // Fetch OSRM route (or cached per patient) with non-blocking fallback to stored duration
  useEffect(() => {
    let cancelled = false;
    const cacheKey = `${patientKey}_${homeLat}_${homeLng}`;
    const fallbackResult = buildRouteResult(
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
      setRouteState(cached);
      onRouteChangeRef.current?.(cached);
      return undefined;
    }

    // Emit immediate non-blocking fallback estimate while OSRM is queried
    setRouteState({ ...fallbackResult, source: "loading" });
    onRouteChangeRef.current?.(fallbackResult);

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
        const computed = buildRouteResult(route.duration / 60, route.distance / 1000, coords, "osrm");
        writeCachedRoute(cacheKey, computed);
        setRouteState(computed);
        onRouteChangeRef.current?.(computed);
      })
      .catch(() => {
        if (cancelled) return;
        setRouteState(fallbackResult);
        onRouteChangeRef.current?.(fallbackResult);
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
        color: "#5F7F67",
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
  }, [routeState, homeLat, homeLng, hospLat, hospLng, mapError, t]);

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
